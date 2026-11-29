const FRIENDLY_NAMES: Record<string, string> = {
  caps_lock: 'CapsLock',
  page_up: 'PgUp',
  page_down: 'PgDn',
  space: 'Space',
  tab: 'Tab',
  insert: 'Ins',
  delete: 'Del',
  home: 'Home',
  end: 'End',
  up: '↑',
  down: '↓',
  left: '←',
  right: '→',
};

export function formatHotkey(raw: string): string {
  if (!raw) return '未设置';
  return raw
    .replace(/[<>]/g, '')
    .split('+')
    .filter(Boolean)
    .map((p) => {
      const low = p.toLowerCase();
      if (FRIENDLY_NAMES[low]) return FRIENDLY_NAMES[low];
      return p.length <= 2 ? p.toUpperCase() : p.charAt(0).toUpperCase() + p.slice(1);
    })
    .join('+');
}
