const fs = require("fs"), vm = require("vm");
const [live, raw] = process.argv.slice(1), opt = JSON.parse(raw);
const els = opt.elements.map((a) => ({ attrs: { ...a }, textContent: a.text || "",
  getAttribute(n) { return n in this.attrs ? this.attrs[n] : null; },
  setAttribute(n, v) { this.attrs[n] = String(v); } }));
let redraws = 0;
const brand = { set innerHTML(v) { redraws++; }, appendChild() {} };
const box = { localStorage: { getItem: () => null, setItem() {} }, Option: function (l, v) { this.value = v; },
  document: { title: "served", documentElement: { style: { setProperty() {} } }, head: { appendChild() {} },
    getElementById: (id) => (id === "brand" ? brand : null), querySelector: () => ({}),
    createElement: () => ({ style: {} }), addEventListener() {},
    querySelectorAll: (sel) => els.filter((e) => e.attrs[sel.slice(1, -1)] !== undefined) },
  window: null };
box.window = box; box.addEventListener = () => {};
box.matchMedia = () => ({ matches: false, addEventListener() {} });
vm.createContext(box);
for (const f of opt.styles ? ["styles.js", "name.js"] : ["name.js"]) vm.runInContext(fs.readFileSync(live + "/" + f, "utf8"), box);
const N = box.NOVA_NAME;
const view = () => els.map((e) => ({ id: e.attrs.id, text: e.textContent, aria: e.attrs["aria-label"],
  title: e.attrs.title }));
const out = { before: view(), steps: [] };
for (const n of opt.names) { N.set(n); out.steps.push({ view: view(), redraws, doc: box.document.title }); }
out.fill = N.fill("{name} and {name}", "none");
console.log(JSON.stringify(out));
