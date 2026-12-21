"use strict";
// Deterministic DOM/image callback substitutes. Real WebEngine checks are separate.
// No dependencies beyond Node's standard library; this is not an app dependency.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const counters = { textWrites: 0, attributeWrites: 0, tagRebuilds: 0, styleWrites: 0, geometryReads: 0 };
class Element {
    constructor(id) {
        this.id = id; this._text = ""; this.attributes = new Map(); this.classes = new Set();
        this.hidden = false; this.disabled = false; this.children = [];
        this.complete = true; this.naturalWidth = 187.5;
        this.classList = { toggle: (key, enabled) => enabled ? this.classes.add(key) : this.classes.delete(key) };
        this.style = new Proxy({}, { set: (target, key, value) => { counters.styleWrites++; target[key] = value; return true; } });
    }
    get textContent() { return this._text; }
    set textContent(value) { counters.textWrites++; this._text = value; }
    get clientWidth() { counters.geometryReads++; return 345; }
    get offsetWidth() { counters.geometryReads++; return 690; }
    get offsetHeight() { counters.geometryReads++; return 300; }
    getAttribute(key) { return this.attributes.has(key) ? this.attributes.get(key) : null; }
    setAttribute(key, value) { counters.attributeWrites++; this.attributes.set(key, value); }
    hasAttribute(key) { return this.attributes.has(key); }
    removeAttribute(key) { counters.attributeWrites++; this.attributes.delete(key); }
    replaceChildren(...items) { counters.tagRebuilds++; this.children = items; }
}
const elements = new Map();
const byId = (id) => { if (!elements.has(id)) elements.set(id, new Element(id)); return elements.get(id); };
const frames = new Map(), listeners = new Map(), images = [], observers = [];
let nextFrame = 1;
class DeferredImage {
    constructor() { this.onload = this.onerror = null; images.push(this); }
    set src(value) { this.value = value; }
}
class Observer {
    constructor(callback) { this.callback = callback; this.disconnected = false; observers.push(this); }
    observe(value) { this.element = value; }
    disconnect() { this.disconnected = true; }
}
const window = { addEventListener: (kind, callback) => listeners.set(kind, callback) };
const context = vm.createContext({ window, document: {
    getElementById: byId, documentElement: new Element("html"), createElement: () => new Element("new")
}, Image: DeferredImage, ResizeObserver: Observer,
    requestAnimationFrame: (callback) => { const key = nextFrame++; frames.set(key, callback); return key; },
    cancelAnimationFrame: (key) => frames.delete(key) });
vm.runInContext(fs.readFileSync(path.join(__dirname, "../voicepack_ui/assets/author_adaptation/card.js"), "utf8"), context);
function flush() {
    let rounds = 0;
    while (frames.size) {
        assert(++rounds < 20, "No unbounded frame scheduling");
        const callbacks = [...frames.values()]; frames.clear(); callbacks.forEach((callback) => callback());
    }
}
function send(value) { window.renderAuthorCard(value); }
const coverA = "data:image/png;base64,QUFB", coverB = "data:image/png;base64,QkJC", coverC = "data:image/png;base64,Q0ND";
const labels = { unknown_author: "作者", updated: "更新", cover_pending: "准备中", cover_load_failed: "加载失败", reduce_motion: true,
    language_names: { "中": "中文" }, tag_names: { "空战": "空战" } };
send({ _revision: 1, _reset: true, info: { title: "first", author: "author", language: ["中"], tags: ["空战"] },
    cover_data_url: coverA, labels });
flush();
assert.equal(images.length, 1);
images[0].onload(); flush();
assert.equal(byId("cover").getAttribute("src"), coverA);
assert.equal(byId("cover").hidden, false);
assert(context.document.documentElement.classes.has("reduce-motion"));

const afterInitial = { ...counters };
for (let index = 2; index <= 61; index++) send({ _revision: index, info: { title: "last " + index } });
assert.equal(frames.size, 1, "Continuous updates share one animation frame");
flush();
assert.equal(byId("title").textContent, "last 61");
assert.equal(byId("author").textContent, "author");
assert.equal(images.length, 1, "Text patches do not decode the cover again");
assert.equal(counters.tagRebuilds, afterInitial.tagRebuilds, "Unchanged tags retain their nodes");
assert.equal(counters.geometryReads, afterInitial.geometryReads, "Text patches do not synchronously measure layout");
assert.equal(counters.textWrites - afterInitial.textWrites, 1, "Only the final changed text is written");
send({ _revision: 1, _reset: true, info: { title: "late initial snapshot" } }); flush();
assert.equal(byId("title").textContent, "last 61", "Late snapshots cannot overwrite a newer delta");
send({ _revision: 61, _reset: true, info: { title: "last 61", author: "full snapshot author", tags: ["tag"] }, cover_data_url: coverA, labels }); flush();
assert.equal(byId("author").textContent, "full snapshot author", "Equal-revision full snapshot fills a partial first message");

send({ _revision: 62, labels: { cover_is_pending: true } }); flush();
assert.equal(byId("cover").getAttribute("src"), coverA);
assert(byId("cover-empty").classes.has("cover-pending"));
assert.equal(byId("cover-empty").textContent, "准备中");
send({ _revision: 63, cover_data_url: coverB, labels: { cover_is_pending: false } }); flush();
const oldCompletion = images[1].onload;
assert.equal(byId("cover").getAttribute("src"), coverA, "Keep previous image until the replacement has decoded");
send({ _revision: 64, cover_data_url: coverC }); flush();
images[2].onload(); flush();
oldCompletion(); flush();
assert.equal(byId("cover").getAttribute("src"), coverC, "Old image completion cannot overwrite the latest image");
assert.equal(byId("cover-empty").hidden, true);
send({ _revision: 65, cover_data_url: "" }); flush();
assert.equal(byId("cover").getAttribute("src"), null);
assert.equal(byId("cover").hidden, true);
send({ _revision: 66, cover_data_url: coverB }); flush();
images[3].onerror(); flush();
assert.equal(byId("cover").getAttribute("src"), null);
assert(byId("cover-empty").classes.has("cover-load-error"));
assert.equal(byId("cover-empty").textContent, "加载失败");

const beforeResize = { ...counters };
for (let index = 0; index < 100; index++) observers[0].callback();
assert.equal(frames.size, 1);
flush();
assert.equal(counters.geometryReads - beforeResize.geometryReads, 3);
assert.equal(counters.styleWrites, beforeResize.styleWrites, "Unchanged dimensions do not rewrite styles");
send({ info: { title: '<img src=x onerror="noExecution">', tags: [] }, cover_data_url: "", labels }); flush();
assert.equal(byId("title").textContent, '<img src=x onerror="noExecution">', "Untrusted text stays literal");
assert.equal(byId("modules").children.length, 0, "Standalone snapshots still replace the full presentation state");
send({ info: { title: "queued, then destroyed" } });
listeners.get("pagehide")();
assert.equal(frames.size, 0);
assert.equal(observers[0].disconnected, true);
send({ info: { title: "after destruction" } }); flush();
assert.notEqual(byId("title").textContent, "after destruction");
console.log(JSON.stringify({ passed: true, scope: "DOM/image callback substitutes, not real WebEngine", counters,
    checks: ["delta merge and revision", "one-frame latest input", "unchanged tags and images", "cover pending/ready/error/order",
        "resize frame coalescing", "literal text", "standalone full snapshots", "pagehide cleanup"] }, null, 2));
