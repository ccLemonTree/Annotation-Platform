import test from 'node:test';
import assert from 'node:assert/strict';
import { draftHistory, changeDraft, undoDraft, redoDraft, hitBoxes, duplicatePairs, zoomView, plateCorners, fitPlateBox, prefillPlate, boxCaption, detectionLabel, labelColor, nextMissingKeypoint } from '../src/components/detectionEditor.ts';

test('helmet head labels display wearing status without renaming unrelated classes', () => {
  assert.equal(detectionLabel('yolov5head'), '已戴安全帽');
  assert.equal(detectionLabel('yolov5nohead'), '未戴安全帽');
  assert.equal(detectionLabel('person'), 'person');
});

const b = { x: 10, y: 10, width: 30, height: 40, label: '车' };
test('plate captions distinguish candidates from reviewed text without changing the box', () => {
  const box = { ...b, label: 'plate', keypoints: Array(4), description: '' };
  assert.equal(boxCaption({ ...box, description: '浙A12345' }), 'plate · 浙A12345');
  const plate_review = { reason: 'low_confidence', candidates: ['浙B12345', '浙B12346'] };
  assert.equal(boxCaption(prefillPlate({ ...box, plate_review })), 'plate · 浙B12345（待复核）');
  const manual = { ...box, plate_review, description: '浙A12345' };
  assert.equal(prefillPlate(manual), manual);
  assert.equal(boxCaption(manual), 'plate · 浙A12345（待复核）');
  assert.equal(boxCaption({ ...box, plate_review: { ...plate_review, candidates: [] } }), 'plate · 未识别（待复核）');
  assert.equal(boxCaption({ ...b, description: '车辆描述' }), '车');
});

test('plate outline follows named corners, not the old detector rectangle', () => {
  const points = [['左上',5,8],['右上',25,4],['右下',28,16],['左下',8,20]]
    .map(([name,x,y])=>({name,x,y,visibility:2}));
  const plate = {...b, label:'plate',keypoints:[points[2],points[1],points[3],points[0]]};
  assert.deepEqual(plateCorners(plate),points);
  const fitted = fitPlateBox(plate);
  assert.deepEqual(fitted,{...plate,x:5,y:4,width:23,height:16});
  assert.deepEqual(hitBoxes([fitted],{x:6,y:5}),[]);
  assert.deepEqual(hitBoxes([fitted],{x:12,y:10}),[0]);
  assert.equal(plateCorners({...plate,label:'person'}),undefined);
  assert.equal(plateCorners({...plate,keypoints:points.slice(1)}),undefined);
  assert.equal(plateCorners({...plate,keypoints:points.map(p=>({...p,visibility:0}))}),undefined);
});

test('continuous focus completes the current box, skips marked points and wraps once', () => {
  const names = ['根部', '顶部'];
  const root = { name: '根部', x: 12, y: 20, visibility: 2 };
  const top = { name: '顶部', x: 14, y: 12, visibility: 1 };
  const complete = { ...b, keypoints: [root, top] };
  const partial = { ...b, keypoints: [root, { ...top, visibility: 0 }] };
  assert.deepEqual(nextMissingKeypoint([b, partial, complete], names, 1), { index: 1, name: '顶部' });
  assert.deepEqual(nextMissingKeypoint([b, complete, complete], names, 1), { index: 0, name: '根部' });
  assert.deepEqual(nextMissingKeypoint([complete, complete, partial], names), { index: 2, name: '顶部' });
  assert.equal(nextMissingKeypoint([complete], names), undefined);
  assert.equal(nextMissingKeypoint([], names), undefined);
});
test('undo/redo restore move, class, delete and negative state; new edit clears redo', () => {
  let history = draftHistory({ boxes: [b], negative: false });
  history = changeDraft(history, { boxes: [{ ...b, x: 20, label: '人' }], negative: false });
  history = changeDraft(history, { boxes: [], negative: true });
  assert.deepEqual(undoDraft(history).present.boxes, [{ ...b, x: 20, label: '人' }]);
  assert.deepEqual(undoDraft(undoDraft(history)).present.boxes, [b]);
  assert.equal(redoDraft(undoDraft(history)).present.negative, true);
  assert.equal(changeDraft(undoDraft(history), { boxes: [b], negative: false }).future.length, 0);
});
test('no-op edits do not consume undo steps; history is bounded', () => {
  let history = draftHistory({ boxes: [b], negative: false });
  assert.equal(changeDraft(history, { boxes: [{ ...b }], negative: false }), history);
  for (let x = 0; x < 150; x++) history = changeDraft(history, { boxes: [{ ...b, x }], negative: false });
  assert.equal(history.past.length, 100);
});
test('overlap selection prefers smaller box and preserves both boxes', () => {
  const boxes = [{ ...b, width: 100, height: 100 }, b, { ...b, x: 200 }];
  assert.deepEqual(hitBoxes(boxes, { x: 20, y: 20 }), [1, 0]);
  assert.deepEqual(hitBoxes(boxes, { x: 0, y: 0 }), []);
  assert.equal(boxes.length, 3);
});
test('duplicate warnings only flag near-identical same-class rectangles', () => {
  assert.deepEqual(duplicatePairs([b, { ...b, x: 11 }, { ...b, label: '人' }]), [[0, 1]]);
  assert.deepEqual(duplicatePairs([b, { ...b, width: 1, height: 1 }]), []);
});
test('zoom keeps the image coordinate under the cursor and clamps scale', () => {
  const view = { x: 100, y: 50, width: 800, height: 600 };
  const point = { x: 300, y: 200 };
  const next = zoomView(view, point, 2, 800, 600);
  assert.equal((point.x - view.x) / view.width, (point.x - next.x) / next.width);
  assert.equal((point.y - view.y) / view.height, (point.y - next.y) / next.height);
  assert.equal(zoomView(view, point, 1000, 800, 600).width, 800 / 8);
  assert.equal(zoomView(view, point, .0001, 800, 600).width, 800 * 5);
});

test('label colors are stable across views and differ for common classes', () => {
  assert.equal(labelColor('车辆'), labelColor('车辆'));
  assert.notEqual(labelColor('车辆'), labelColor('行人'));
  assert.notEqual(labelColor('car'), labelColor('person'));
  const labels = ['车辆', '行人', 'car', 'person'];
  assert.equal(new Set(labels.map(label => labelColor(label, labels))).size, labels.length);
  assert.equal(labelColor('车辆', labels), labelColor('车辆', [...labels]));
  assert.equal(labelColor('unknown', labels), labelColor('unknown'));
});
