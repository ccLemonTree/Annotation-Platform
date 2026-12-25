"""In-memory dry-run execution of workflow DAGs on 1-3 sample assets (zero DB writes)."""
import asyncio
import base64
from io import BytesIO
from time import perf_counter
import httpx
from fastapi import HTTPException
from PIL import Image, ImageDraw
from sqlalchemy import select

from models import Annotation, Asset
from schemas.object_attributes import AttributeSchema
from schemas.project_work import MODEL_WORKFLOW_OPERATIONS, OPERATION_TITLES, WorkflowDryRunRequest, resolve_workflow_dag
from services import workflow_builtins as builtins
from services.automation_review import audit_image, auto_pass
from services.image_quality import analyze as quality_analyze
from services.image_semantics import caption, classify_image, model_snapshot, validate_snapshots
from services.project_workflow import classification_options, workflow_input_scope
from services.keypoint_preannotation import crop_target_box, predict_keypoints, workflow_keypoint_names
from services.model_inference import infer
from services.object_attributes import analyze as analyze_attributes
from services.project_work import crop_attribute_template, crop_label, crop_region, map_crop_boxes, pending_yolo_hint, read_content
from services.annotation_inputs import pending_model_negative
from services.script_sandbox import run_script

MAX_STAGE_ITEMS = 6


def _preview_data_url(content: bytes, max_side: int = 280, *, boxes=()) -> str:
    with Image.open(BytesIO(content)) as opened:
        pic = opened.convert('RGB')
        if boxes:
            draw = ImageDraw.Draw(pic)
            for box in boxes:
                x, y = box['x'], box['y']
                draw.rectangle((x, y, x+box['width'], y+box['height']), outline='#ffcf33', width=max(2, max(pic.size)//140))
        pic.thumbnail((max_side, max_side))
        out = BytesIO()
        pic.save(out, format='JPEG', quality=82)
    return 'data:image/jpeg;base64,' + base64.b64encode(out.getvalue()).decode('ascii')


async def run_dry_run(db, project, request: WorkflowDryRunRequest) -> dict:
    topo_keys, by_key, adj, entry_keys, resolved_edges = resolve_workflow_dag(request.steps, request.edges)

    if project.task_type != 'detection' and any(step.inherit_boxes for step in request.steps):
        raise HTTPException(400, '继承检测框仅支持检测项目')
    conds = await workflow_input_scope(db,project,request)
    query = select(Asset).where(Asset.project_id == project.id, *conds).order_by(Asset.created_at.desc(), Asset.id)
    if request.sample_asset_ids:
        unique_ids = list(dict.fromkeys(request.sample_asset_ids))[:3]
        assets = list((await db.scalars(query.where(Asset.id.in_(unique_ids)))).all())
        if len(assets) != len(unique_ids):
            raise HTTPException(404, '所选试运行样本图片不存在或不属于当前项目，或已不符合输入筛选条件')
    else:
        assets = list((await db.scalars(query.limit(2))).all())
        if not assets:
            raise HTTPException(400, '当前输入范围没有匹配图片，请调整筛选条件')

    annotations = {
        ann.asset_id: ann for ann in (await db.scalars(
            select(Annotation).where(Annotation.asset_id.in_([a.id for a in assets]), Annotation.is_latest.is_(True))
        )).all()
    }

    from services.plate_ocr import plate_options, recognize
    plates = {key: plate_options(project, step.labels) for key, step in by_key.items() if step.operation == 'plate_ocr'}
    snapshots: dict[str, dict] = {}
    classifications = {}
    keypoint_definitions = {}
    for key in topo_keys:
        step = by_key[key]
        if step.operation in MODEL_WORKFLOW_OPERATIONS:
            kind = 'detection' if step.operation in ('crop', 'detect', 'preannotate') else ('caption', 'llm') if step.operation == 'preannotate_keypoints' else 'caption'
            snapshots[key] = await model_snapshot(db, project.tenant_id, step.model_id, kind)
            if step.operation == 'preannotate_keypoints':
                keypoint_definitions[key] = workflow_keypoint_names(project, step.keypoint_names, snapshots[key]['config']['protocol'])
            if step.operation == 'classify':
                classifications[key] = classification_options(project, step, snapshots[key]['config']['protocol'])

    project_id_str = str(project.id)
    project_labels = list((project.label_schema or {}).get('labels') or [])
    project_attr_def = request.attribute_schema.model_dump() if request.attribute_schema else (project.label_schema or {}).get('object_attributes')

    from services.project_labels import crop_source_boxes
    inherits=any(step.inherit_boxes for step in request.steps)
    initial_items = []
    for asset in assets:
        content = await read_content(asset)
        ann = annotations.get(asset.id)
        data = dict(ann.annotation_data) if ann else {}
        crop = (asset.device_info or {}).get('crop') or {}
        initial_items.append({
            'sample_id': str(asset.id),
            'asset_id': str(asset.id),
            'original_name': asset.original_name,
            'content': content,
            'width': asset.width,
            'height': asset.height,
            'source_type': asset.source_type,
            'crop_label': crop_label(asset),
            'boxes': await crop_source_boxes(db,project,data) if inherits else list(data.get('boxes') or []),
            'manual_review': bool(ann and (ann.review_by_kind or {}).get('crop_manual_review')),
            'crop_target_box': crop_target_box(crop['box'], crop['region'], asset.width, asset.height)
                if asset.source_type == 'model_crop' and 'boxes' not in data and crop.get('box') and crop.get('region') else None,
            'attributes': dict(data.get('attributes') or {}),
            'description': str(data.get('description') or ''),
            'classification_labels': data.get('labels') or [],
            'has_annotation': ann is not None,
            'preserve_boxes': 'boxes' in data and not (request.input_filter and request.input_filter.status in
                ('ai_empty','unannotated_or_ai_empty') and pending_model_negative(ann)),
            'annotation_source': ann.annotation_source if ann else None,
        })

    configs = await validate_snapshots(db, project.tenant_id, snapshots.values(), lock=False)
    # Ensure read-only session leaves zero pending state before network/sandbox execution.
    await db.rollback()

    queues: dict[str, list[dict]] = {k: [] for k in topo_keys}
    for entry in entry_keys:
        queues[entry] = [dict(item) for item in initial_items]

    node_reports = []
    async with httpx.AsyncClient(follow_redirects=False, timeout=90.0) as client:
        for node_key in topo_keys:
            step = by_key[node_key]
            title = step.title or OPERATION_TITLES.get(step.operation, step.operation)
            incoming = queues[node_key][:MAX_STAGE_ITEMS]
            t0 = perf_counter()
            item_summaries = []
            routed_outputs: list[tuple[set[str], list[dict]]] = []
            seen_phashes: list[str] = []
            node_error = None

            try:
                for sim in incoming:
                    op = step.operation
                    width, height = sim['width'], sim['height']
                    content = sim['content']
                    if op == 'plate_ocr':
                        res = await recognize(content, width, height, plates[node_key])
                        next_sim = sim if sim.get('has_annotation') or not res['annotation'] else {
                            **sim, **res['annotation'], 'has_annotation': True, 'annotation_source': 'auto'}
                        routed_outputs.append(({'default'}, [next_sim]))
                        item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': res['reason'],
                                               'plates': res['plates'], 'boxes': res['boxes'],
                                               'preview_url': _preview_data_url(content), 'width': width, 'height': height})
                    elif op == 'branch':
                        res = builtins.execute_branch(
                            width=width, height=height, crop_label=sim['crop_label'],
                            boxes=sim['boxes'], attributes=sim['attributes'],
                            config=step.branch_config.model_dump(),
                            classification_labels=sim.get('classification_labels') or [],
                        )
                        handles = set(res['matched_branches'])
                        routed_outputs.append((handles, [sim]))
                        item_summaries.append({
                            'name': sim['original_name'], 'passed': True,
                            'reason': res['reason'], 'branches': res['matched_branches'],
                        })
                    elif op == 'img_filter':
                        fcfg = step.img_filter_config.model_dump()
                        res = await asyncio.to_thread(builtins.execute_img_filter, content, fcfg, seen_phashes)
                        if res['passed'] and res.get('phash'):
                            seen_phashes.append(res['phash'])
                        if res['passed']:
                            routed_outputs.append(({'default'}, [sim]))
                        item_summaries.append({
                            'name': sim['original_name'], 'passed': res['passed'],
                            'reason': res['reason'], 'metrics': res['metrics'],
                        })
                    elif op == 'box_clean':
                        res = builtins.execute_box_clean(sim['boxes'], width, height, step.box_clean_config.model_dump())
                        next_sim = {**sim, 'boxes': res['boxes']}
                        if res['passed']:
                            routed_outputs.append(({'default'}, [next_sim]))
                        item_summaries.append({
                            'name': sim['original_name'], 'passed': res['passed'],
                            'reason': res['reason'], 'boxes': res['boxes'][:30],
                            'preview_url': _preview_data_url(content),
                            'width': width, 'height': height,
                        })
                    elif op == 'img_transform':
                        res = await asyncio.to_thread(
                            builtins.execute_img_transform, content,
                            project_id=project_id_str, asset_id=sim['asset_id'],
                            boxes=sim['boxes'], crop_label=sim['crop_label'],
                            config=step.img_transform_config.model_dump(),
                        )
                        derived_sims = []
                        previews = []
                        for idx, c in enumerate(res['crops'][:4]):
                            derived_sims.append({
                                **sim, 'original_name': f"{sim['original_name']}#变换{idx+1}",
                                'content': c['content'], 'width': c['width'], 'height': c['height'],
                                'source_type': 'model_crop', 'crop_label': c['box']['label'], 'boxes': [],
                            })
                            previews.append(_preview_data_url(c['content']))
                        routed_outputs.append(({'default'}, derived_sims))
                        item_summaries.append({
                            'name': sim['original_name'], 'passed': True,
                            'reason': res['reason'], 'derived_previews': previews,
                        })
                    elif op == 'script':
                        scfg = step.script_config
                        res = await run_script(
                            scfg.code, content, width=width, height=height,
                            original_name=sim['original_name'], source_type=sim['source_type'],
                            crop_label=sim['crop_label'], boxes=sim['boxes'],
                            attributes=sim['attributes'], description=sim['description'],
                            timeout_seconds=scfg.timeout_seconds,
                        )
                        passed = bool(res.get('passed', True))
                        handles = set(res.get('branch') or []) | ({'default'} if passed else set())
                        previews = []
                        if res.get('derived'):
                            derived_sims = []
                            for idx, d in enumerate(res['derived'][:4]):
                                derived_sims.append({
                                    **sim, 'original_name': f"{sim['original_name']}#脚本衍生{idx+1}",
                                    'content': d['content'], 'width': d['width'], 'height': d['height'],
                                    'source_type': 'model_crop', 'crop_label': d.get('label') or sim['crop_label'],
                                    'boxes': res.get('boxes', []),
                                })
                                previews.append(_preview_data_url(d['content']))
                            if handles:
                                routed_outputs.append((handles, derived_sims))
                        else:
                            next_sim = {
                                **sim,
                                'boxes': res.get('boxes', sim['boxes']),
                                'attributes': res.get('attributes', sim['attributes']),
                                'description': res.get('description', sim['description']),
                            }
                            if handles and (passed or res.get('branch')):
                                routed_outputs.append((handles, [next_sim]))
                        summary_row = {
                            'name': sim['original_name'], 'passed': passed,
                            'reason': res.get('reason') or ('脚本通过' if passed else '脚本过滤'),
                            'logs': res.get('logs') or [],
                            'boxes': res.get('boxes', [])[:30] if 'boxes' in res else undefined_to_none(None),
                            'attributes': res.get('attributes'),
                            'description': res.get('description'),
                            'derived_previews': previews,
                        }
                        if not res.get('derived') and res.get('boxes'):
                            summary_row.update(preview_url=_preview_data_url(content), width=width, height=height)
                        item_summaries.append(summary_row)
                    else:
                        cfg = configs[snapshots[node_key]['id']]
                        if op == 'caption':
                            desc = await caption(cfg, content, step.prompt, client)
                            next_sim = {**sim, 'description': desc}
                            routed_outputs.append(({'default'}, [next_sim]))
                            item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': desc[:200], 'description': desc})
                        elif op == 'classify':
                            options = classifications[node_key]
                            if sim.get('has_annotation') and not step.overwrite_classification:
                                labels = sim['classification_labels']
                                reason = '保留已有标注'
                            else:
                                labels = await classify_image(cfg, content, step.prompt, options['labels'], options['classification_mode'], client)
                                reason = '分类：' + '、'.join(labels)
                            routed_outputs.append(({'default'}, [{**sim, 'classification_labels': labels, 'has_annotation': True}]))
                            item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': reason, 'labels': labels})
                        elif op in ('quality', 'filter'):
                            qres = await quality_analyze(cfg, content, step.prompt, client)
                            if qres['passed']:
                                routed_outputs.append(({'default'}, [sim]))
                            item_summaries.append({'name': sim['original_name'], 'passed': qres['passed'], 'reason': qres['reason']})
                        elif op == 'attributes':
                            if step.attribute_templates:
                                dev_info = {'crop': {'box': {'label': sim['crop_label']}}} if sim['crop_label'] else {}
                                fake_asset = type('SimObj', (), {'source_type': sim['source_type'], 'device_info': dev_info})()
                                lbl, _, schema = crop_attribute_template(fake_asset, [t.model_dump() for t in step.attribute_templates])
                                if schema is None:
                                    item_summaries.append({'name': sim['original_name'], 'passed': False, 'reason': f'裁剪类别「{lbl or "无"}」未匹配属性模板（已跳过）'})
                                    continue
                            else:
                                if not project_attr_def:
                                    raise HTTPException(400, '请先配置目标与属性后再试运行属性分析')
                                schema = AttributeSchema.model_validate(project_attr_def).model_dump()
                            attrs = await analyze_attributes(cfg, content, schema, client, prompt=step.prompt, attribute_prompt=step.attribute_prompt,
                                                             review=step.review_attributes)
                            next_sim = {**sim, 'attributes': attrs}
                            routed_outputs.append(({'default'}, [next_sim]))
                            reason = f'识别 {len(attrs)} 项属性'
                            if step.review_attributes:
                                reason += '，需人工复核' if any(v['value'] is None for v in attrs.values()) else '，AI 复核一致'
                            item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': reason, 'attributes': attrs})
                        elif op == 'preannotate' and sim.get('preserve_boxes'):
                            routed_outputs.append(({'default'}, [sim]))
                            item_summaries.append({'name':sim['original_name'],'passed':True,'reason':'已保留已有检测框或负样本'})
                        elif op == 'preannotate_keypoints':
                            boxes = sim['boxes']
                            if not boxes and sim.get('crop_target_box'):
                                boxes = [sim['crop_target_box']]
                            result = await predict_keypoints(cfg, content, width, height, boxes,
                                step.keypoint_names or keypoint_definitions[node_key], mode=step.keypoint_mode,
                                expansion=step.keypoint_expansion, labels=step.labels, prompt=step.prompt,
                                overwrite=step.overwrite_keypoints, client=client)
                            routed_outputs.append(({'default'}, [{**sim, 'boxes': result}]))
                            item_summaries.append({'name': sim['original_name'], 'passed': True,
                                'reason': '关键点预标注完成' if result is not boxes else '无待补标关键点',
                                'boxes': result[:30], 'preview_url': _preview_data_url(content), 'width': width, 'height': height})
                        elif op == 'ai_review':
                            if hint := pending_yolo_hint(sim['boxes']):
                                routed_outputs.append(({'default'}, [sim]))
                                item_summaries.append({'name':sim['original_name'], 'passed':True, 'reason':hint})
                            elif sim.get('manual_review'):
                                routed_outputs.append(({'default'}, [sim]))
                                item_summaries.append({'name':sim['original_name'], 'passed':True, 'reason':'映射框重叠或截断，需人工复核'})
                            elif not sim['boxes']:
                                routed_outputs.append(({'default'}, [sim]))
                                item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': '无待审正样本框，转人工审核'})
                            else:
                                ev = await audit_image(cfg, content, sim['boxes'], step.labels or project_labels, step.expansion, step.prompt, client)
                                ok = auto_pass(sim['boxes'], ev, step.auto_approve_confidence, True)
                                routed_outputs.append(({'default'}, [sim]))
                                item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': ('AI 审核通过：' if ok else '转人工审核：') + ev['reason']})
                        else:
                            cfg = cfg.model_copy(update={'confidence': step.confidence, 'labels': step.labels or cfg.labels})
                            det = await infer(cfg, content, width, height, step.prompt, client=client)
                            allowed_labels = {cfg.label_mapping.get(l, l) for l in step.labels}
                            boxes = [b for b in det['boxes'] if not allowed_labels or b['label'] in allowed_labels]
                            if op == 'detect':
                                passed = bool(boxes)
                                if passed:
                                    routed_outputs.append(({'default'}, [{**sim, 'before_detect':sim.get('before_detect',sim['boxes']), 'boxes': boxes}]))
                                item_summaries.append({'name': sim['original_name'], 'passed': passed, 'reason': f'检出 {len(boxes)} 个目标', 'boxes': boxes[:30], 'preview_url': _preview_data_url(content), 'width': width, 'height': height})
                            elif op == 'preannotate':
                                updated = {**sim, 'boxes':boxes, 'preserve_boxes':True}
                                updated.pop('before_detect', None)
                                routed_outputs.append(({'default'}, [updated]))
                                item_summaries.append({'name': sim['original_name'], 'passed': True, 'reason': f'预标注 {len(boxes)} 个目标框', 'boxes': boxes[:30], 'preview_url': _preview_data_url(content), 'width': width, 'height': height})
                            else:
                                derived_sims = []
                                with Image.open(BytesIO(content)) as opened:
                                    pic = opened.convert('RGB')
                                    regions = []
                                    for idx, box in enumerate(boxes):
                                        reg = crop_region(box, width, height, step.expansion)
                                        if max(reg[2] - reg[0], reg[3] - reg[1]) < step.min_crop_long_edge:
                                            continue
                                        regions.append(reg)
                                        if len(derived_sims) >= MAX_STAGE_ITEMS:
                                            continue
                                        buf = BytesIO()
                                        pic.crop(reg).save(buf, format='PNG')
                                        raw_c = buf.getvalue()
                                        child = {
                                            **sim, 'original_name': f"{sim['original_name']}#{box['label']}_{idx+1}",
                                            'content': raw_c, 'width': reg[2] - reg[0], 'height': reg[3] - reg[1],
                                            'source_type': 'model_crop', 'crop_label': box['label'], 'boxes': [],
                                            'has_annotation': False, 'preserve_boxes': False, 'manual_review': False,
                                            'crop_target_box': crop_target_box(box, reg, reg[2] - reg[0], reg[3] - reg[1]),
                                        }
                                        child.pop('before_detect', None)
                                        derived_sims.append(child)
                                reason = f'切出 {len(derived_sims)} 张目标子图'
                                if step.inherit_boxes:
                                    mapped = map_crop_boxes(sim.get('before_detect',sim['boxes']), regions, step.min_box_retention)
                                    for child, (items, manual) in zip(derived_sims, mapped):
                                        child.update(boxes=items, preserve_boxes=bool(items), has_annotation=bool(items),
                                                     manual_review=manual, crop_target_box=None)
                                    reason += f'，映射 {sum(len(c["boxes"]) for c in derived_sims)} 个框，未匹配 {sum(not c["boxes"] for c in derived_sims)} 张'
                                    if hint := pending_yolo_hint(b for child in derived_sims for b in child['boxes']):
                                        reason += '。' + hint
                                previews = [_preview_data_url(c['content'], boxes=c['boxes']) for c in derived_sims[:4]]
                                if derived_sims:
                                    routed_outputs.append(({'default'}, derived_sims))
                                item_summaries.append({
                                    'name': sim['original_name'], 'passed': bool(derived_sims),
                                    'reason': reason,
                                    'derived_previews': previews,
                                })
            except HTTPException as exc:
                node_error = str(exc.detail)
            except Exception as exc:
                node_error = str(exc)[:300]

            out_count = sum(len(items) for _, items in routed_outputs)
            for handles, out_items in routed_outputs:
                for edge_handle, tgt_key in adj[node_key]:
                    if edge_handle in handles and len(queues[tgt_key]) < MAX_STAGE_ITEMS:
                        queues[tgt_key].extend(out_items[:MAX_STAGE_ITEMS - len(queues[tgt_key])])

            node_reports.append({
                'node_key': node_key,
                'title': title,
                'operation': step.operation,
                'duration_ms': int(round((perf_counter() - t0) * 1000)),
                'input_count': len(incoming),
                'output_count': out_count,
                'error': node_error,
                'items': [{k: v for k, v in row.items() if v is not None} for row in item_summaries],
            })

    return {
        'sample_count': len(initial_items),
        'samples': [{'asset_id': s['asset_id'], 'original_name': s['original_name'], 'width': s['width'], 'height': s['height']} for s in initial_items],
        'edges': [e.model_dump() for e in resolved_edges],
        'nodes': node_reports,
    }


def undefined_to_none(val):
    return val
