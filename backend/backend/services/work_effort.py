"""Count completed human operations without treating short legacy heartbeats as full viewing time."""
from collections import defaultdict
from datetime import timedelta


def _paired(save, review):
    if (save.action not in ('create', 'update') or review.action not in ('approve', 'reject')
            or not save.asset_id or not save.annotation_id
            or (save.project_id, save.asset_id, save.annotation_id) != (review.project_id, review.asset_id, review.annotation_id)):
        return False
    if save.work_session is not None or review.work_session is not None:
        return bool(save.work_session and save.work_session == review.work_session)
    return review.created_at - save.created_at <= timedelta(seconds=2)


def _empty():
    return {mode: dict(count=0, approved=0, rejected=0, measured_count=0, measured_seconds=0,
                       estimated_count=0, estimated_seconds=0, untracked=0)
            for mode in ('review', 'combined', 'annotation')}


def _chart_group():
    return dict(images=set(), count=0, measured_count=0, measured_seconds=0,
                estimated_count=0, estimated_seconds=0)


def summarize_operations(events, intervals, window=None):
    # A session is client-generated. Never credit another user's time or a different image.
    clocks = defaultdict(list)
    for interval in intervals:
        key = (interval.user_id, interval.project_id, interval.asset_id, str(interval.session_id))
        clocks[key].append(interval)
    by_user = defaultdict(list)
    for event in events:
        by_user[event.user_id].append(event)
    users = {}
    totals = _empty()
    all_images = defaultdict(set)
    by_date, by_project = defaultdict(_chart_group), defaultdict(_chart_group)
    offset = timedelta(minutes=window.utc_offset_minutes if window else 480)
    for uid, records in by_user.items():
        records.sort(key=lambda e: (e.created_at, e.action not in ('create', 'update')))
        groups = _empty()
        days, projects = defaultdict(_chart_group), defaultdict(_chart_group)
        users[uid] = dict(operations=groups, by_date=days, by_project=projects)
        images = defaultdict(set)
        spans = []
        destinations = {}
        index = 0
        previous = None
        while index < len(records):
            first = last = records[index]
            if index+1 < len(records) and _paired(first, records[index+1]):
                index += 1
                last = records[index]
                mode = 'combined'
            else:
                mode = 'review' if first.action in ('approve','reject','match_review') else 'annotation'
            row = groups[mode]
            # Credit a paired save and review once, on the day the operation finished.
            day = days[(last.created_at + offset).date()]
            project = projects[last.project_id]
            for bucket in (day, project):
                bucket['count'] += 1
                if first.asset_id is not None:
                    bucket['images'].add(first.asset_id)
            row['count'] += 1
            if first.asset_id is not None:
                images[mode].add(first.asset_id)
            row['approved'] += last.action == 'approve'
            row['rejected'] += last.action == 'reject'
            stamp = first.work_session
            if stamp is not None:
                key = uid, first.project_id, first.asset_id, stamp['session_id']
                parts = clocks.pop(key, [])
                # Ignore partial deliveries instead of dividing by a fragment of a session.
                if parts and len(parts) == stamp['sequence'] and max(p.sequence for p in parts) == len(parts):
                    for part in parts:
                        start = max(part.started_at, window.start) if window and window.start else part.started_at
                        stop = min(part.ended_at, window.end) if window and window.end else part.ended_at
                        spans.append((start, stop, index, 'measured'))
                    destinations[index] = (row, day, project)
            elif (previous and previous.project_id == first.project_id and previous.asset_id and first.asset_id
                  and timedelta(0) < first.created_at - previous.created_at <= timedelta(seconds=60)):
                spans.append((previous.created_at, first.created_at, index, 'estimated'))
                destinations[index] = (row, day, project)
            previous = last
            index += 1

        # Overlapping tabs share a single clock. Give each instant to only one operation.
        credited = set()
        end = None
        for start, stop, index, source in sorted(spans):
            if end is not None:
                start = max(start, end)
            if start >= stop:
                continue
            end = stop
            elapsed = (stop-start).total_seconds()
            for bucket in destinations[index]:
                bucket[source+'_seconds'] += elapsed
                bucket[source+'_count'] += index not in credited
            credited.add(index)
        for mode, row in groups.items():
            row['untracked'] = row['count']-row['measured_count']-row['estimated_count']
            for key, value in row.items():
                totals[mode][key] += value
            row['images'] = len(images[mode])
            all_images[mode].update(images[mode])
        # Merge member image sets before replacing them with their individual counts.
        for member, overall in ((days, by_date), (projects, by_project)):
            for key, bucket in member.items():
                target = overall[key]
                target['images'].update(bucket['images'])
                for field in ('count', 'measured_count', 'measured_seconds', 'estimated_count', 'estimated_seconds'):
                    target[field] += bucket[field]
                bucket['images'] = len(bucket['images'])
    for mode, row in totals.items():
        row['images'] = len(all_images[mode])
    for series in (by_date, by_project):
        for bucket in series.values():
            bucket['images'] = len(bucket['images'])
    return users, totals, by_date, by_project
