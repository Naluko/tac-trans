// 运行实际设置页回调，仅替换 React 渲染和 API 传输，捕获序列化后的请求体。
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

async function capture({ config, draft, presets = {}, saveEdits }) {
  const source = fs.readFileSync(path.join(__dirname, '../src/components/SettingsModal.tsx'), 'utf8');
  const { outputText } = ts.transpileModule(source, { compilerOptions: {
    module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2022,
  } });
  let handlers, save;
  const payloads = {};
  const api = {
    updateConfig(body) { payloads.save = body; return { config: body }; },
    testStt(body) { payloads.stt = body; return {}; },
    speakTarget(text, label, options) { payloads.tts = options.tts_overrides; },
  };
  function element(type, props) {
    if (type === 'button' && props.children?.includes?.('保存配置')) save = props.onClick;
    if (props.onTestStt && props.onTestTts) handlers = props;
    return null;
  }
  // 复用同一组状态与 ref，实际走打开、编辑、重新渲染及保存回调。
  let cursor = 0;
  const slots = [], effects = [];
  const hooks = {
    useState(value) {
      const i = cursor++;
      if (!(i in slots)) slots[i] = typeof value === 'function' ? value() : value;
      return [slots[i], next => { slots[i] = typeof next === 'function' ? next(slots[i]) : next; }];
    },
    useEffect(fn) { effects.push(fn); },
    useRef(value) { const i = cursor++; return slots[i] ||= { current: value }; },
  };
  const mocks = { react: hooks, 'react/jsx-runtime': { jsx: element, jsxs: element }, '../api': { api } };
  const component = {};
  new Function('exports', 'require', outputText)(component, id => mocks[id] || {});
  function render() {
    cursor = 0;
    component.SettingsModal({ open: true, config, presets, onSaved() {}, onClose() {}, onNotify(level, message) {
      if (level === 'error') throw new Error(message);
    } });
    effects.splice(0).forEach(run => run());
  }
  render();
  render();
  for (const next of saveEdits || [draft]) {
    handlers.onChange(next);
    render();
  }
  if (saveEdits) {
    await save();
  } else {
    await handlers.onTestStt();
    await handlers.onTestTts();
  }
  return payloads;
}

capture(JSON.parse(fs.readFileSync(0, 'utf8')))
  .then(result => process.stdout.write(JSON.stringify(result)))
  .catch(error => { console.error(error); process.exitCode = 1; });
