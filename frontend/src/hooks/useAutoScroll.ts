import { useLayoutEffect, useRef } from 'react';

const BOTTOM_THRESHOLD_PX = 48;

export function useAutoScroll(tailKey: string, enabled = true) {
  const ref = useRef<HTMLDivElement>(null);
  const following = useRef(true);

  const onScroll = () => {
    const el = ref.current;
    if (el) following.current = el.scrollHeight - el.clientHeight - el.scrollTop <= BOTTOM_THRESHOLD_PX;
  };

  useLayoutEffect(() => {
    // 弹窗重开或列表清空后，从最新记录恢复跟随。
    if (!enabled || !tailKey) following.current = true;
    const el = ref.current;
    if (enabled && el && following.current) el.scrollTop = el.scrollHeight;
  }, [enabled, tailKey]);

  return { ref, onScroll };
}
