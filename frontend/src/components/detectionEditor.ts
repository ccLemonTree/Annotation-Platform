export type Keypoint = { name: string; x: number; y: number; visibility: 0 | 1 | 2 };
export type DetectionTool = 'draw' | 'select' | 'keypoint';
export type Box = { x: number; y: number; width: number; height: number; label: string; yolo_class_id?: number; keypoints?: Keypoint[];
  labels?: string[]; attributes?: Record<string,string|null>; description?: string; plate_review?: {reason:string; candidates:string[]} };
export function translateKeypoints(box: Box, x: number, y: number, width: number, height: number, names?: string[]): Box {
  if (!box.keypoints) return { ...box, x, y };
  return { ...box, x, y, keypoints: box.keypoints.map(point => point.visibility && (!names || names.includes(point.name)) ? {
    ...point, x: Math.max(0, Math.min(width, point.x + x - box.x)),
    y: Math.max(0, Math.min(height, point.y + y - box.y)),
  } : point) };
}

export type Draft = { boxes: Box[]; negative: boolean;description?:string };
export type DraftHistory = { past: Draft[]; present: Draft; future: Draft[] };
export type View = { x: number; y: number; width: number; height: number };
export const draftHistory = (present: Draft): DraftHistory => ({ past: [], present, future: [] });
export function changeDraft(history: DraftHistory, next: Draft): DraftHistory {
  if(next.description===undefined&&history.present.description!==undefined)next={...next,description:history.present.description};
  if (JSON.stringify(history.present) === JSON.stringify(next)) return history;
  return { past: [...history.past, history.present].slice(-100), present: next, future: [] };
}
export function undoDraft(history: DraftHistory): DraftHistory {
  if (!history.past.length) return history;
  return { past: history.past.slice(0, -1), present: history.past.at(-1)!, future: [history.present, ...history.future] };
}
export function redoDraft(history: DraftHistory): DraftHistory {
  if (!history.future.length) return history;
  return { past: [...history.past, history.present], present: history.future[0], future: history.future.slice(1) };
}
export const hasPlateNumber = (box: Box) => !!box.plate_review || box.label === 'plate' || box.label === '车牌'
  || (box.description !== undefined && box.keypoints?.length === 4);

const cornerNames = ['左上', '右上', '右下', '左下'];

export function plateCorners(box: Box) {
  const points = box.keypoints;
  if (!points || points.length !== 4 || points.some(p => !p.visibility)) return;
  if (!hasPlateNumber(box)) return;
  if (points.every(p => p.x === points[0].x) || points.every(p => p.y === points[0].y)) return;
  const ordered = cornerNames.map(name => points.find(p => p.name === name));
  return ordered.every((p): p is Keypoint => !!p) ? ordered : points;
}

export function fitPlateBox(box: Box): Box {
  const points = plateCorners(box);
  if (!points) return box;
  const xs = points.map(p => p.x), ys = points.map(p => p.y);
  const x = Math.min(...xs), y = Math.min(...ys);
  const width = Math.max(...xs) - x, height = Math.max(...ys) - y;
  return { ...box, x, y, width, height };
}

export function hitBoxes(boxes: Box[], point: { x: number; y: number }) {
  return boxes.map((box, i) => ({ box, i })).filter(({ box }) => {
    const corners = plateCorners(box);
    if (!corners) return point.x >= box.x && point.x <= box.x + box.width && point.y >= box.y && point.y <= box.y + box.height;
    // Include the edges as well as the interior of a convex plate.
    const sides = corners.map((a,i) => {
      const b = corners[(i+1)%4];
      return (b.x-a.x)*(point.y-a.y) - (b.y-a.y)*(point.x-a.x);
    });
    return sides.some(s => s !== 0) && (sides.every(s => s >= 0) || sides.every(s => s <= 0));
  })
    .sort((a, b) => a.box.width * a.box.height - b.box.width * b.box.height || b.i - a.i).map(({ i }) => i);
}
export function nextMissingKeypoint(boxes: Box[], names: string[], start = 0) {
  for (let offset = 0; offset < boxes.length; offset++) {
    const index = (start + offset) % boxes.length;
    const name = names.find(name => !boxes[index].keypoints?.some(point => point.name === name && point.visibility));
    if (name) return { index, name };
  }
}
export function duplicatePairs(boxes: Box[]) {
  const pairs: [number, number][] = [];
  for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
    const a = boxes[i], b = boxes[j];
    if (a.label !== b.label) continue;
    const intersection = Math.max(0, Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x)) *
      Math.max(0, Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y));
    const union = a.width * a.height + b.width * b.height - intersection;
    if (union > 0 && intersection / union >= .9) pairs.push([i, j]);
  }
  return pairs;
}
export function zoomView(view: View, point: { x: number; y: number }, factor: number, width: number, height: number): View {
  const scale = Math.max(.2, Math.min(8, width / view.width * factor));
  const w = width / scale, h = height / scale;
  return { x: point.x - (point.x - view.x) * w / view.width, y: point.y - (point.y - view.y) * h / view.height, width: w, height: h };
}

export function detectionLabel(label: string): string {
  if (label === 'yolov5head') return '已戴安全帽';
  if (label === 'yolov5nohead') return '未戴安全帽';
  return label;
}

export function prefillPlate(box: Box): Box {
  if (box.description || !box.plate_review) return box;
  const number = box.plate_review.candidates.find(text => text.trim())?.trim();
  return number ? { ...box, description: number } : box;
}

export function boxCaption(box: Box): string {
  const label = detectionLabel(box.label);
  if (box.plate_review) {
    return label + ' · ' + (box.description || '未识别') + '（待复核）';
  }
  return box.keypoints?.length === 4 && box.description ? label + ' · ' + box.description : label;
}

export function labelColor(label: string, labels: string[] = []) {
  const index = labels.indexOf(label);
  if (index >= 0) return `hsl(${index * 137.508 % 360} 90% 60%)`;
  let hash = 2166136261;
  for (const char of label) hash = Math.imul(hash ^ char.codePointAt(0)!, 16777619);
  // shortcut: 32-bit hashes can collide; use project-level color assignments if collisions occur.
  return `hsl(${(hash >>> 0) / 4294967296 * 360} 90% 60%)`;
}
