export function duration(seconds:number) {
  if (!seconds) return '—';
  if (seconds < 1) return '< 00:00:01';
  const total = Math.round(seconds);
  return [Math.floor(total/3600), Math.floor(total/60)%60, total%60]
    .map(part=>String(part).padStart(2,'0')).join(':');
}

export const hourlyRate = (count:number, seconds:number) => count && seconds ? count*3600/seconds : null;
