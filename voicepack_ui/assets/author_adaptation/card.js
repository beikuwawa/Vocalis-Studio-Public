"use strict";
// Local presentation only. No navigation, filesystem or installation actions.
(function () {
const byId = (id) => document.getElementById(id);
let state = {}, revision = -1, frame = 0, renderDirty = false, fitDirty = true, retired = false;
let tagKey = null, lastScale = null, lastHeight = null;
let lastCanvasWidth = 0, lastCanvasHeight = 0;
let coverSource = null, coverGeneration = 0, candidate = null, coverResult = { kind: "empty" };
let readyFrameA = 0, readyFrameB = 0, firstFrameStatus = Object.freeze({ ready: false });
Object.defineProperty(window, "authorCardFirstFrame", { get: () => firstFrameStatus });

function invalidateFirstFrame() {
    if (readyFrameA) cancelAnimationFrame(readyFrameA);
    if (readyFrameB) cancelAnimationFrame(readyFrameB);
    readyFrameA = readyFrameB = 0;
    firstFrameStatus = Object.freeze({ ready: false, revision });
}
function queueFirstFrameCheck() {
    invalidateFirstFrame();
    const info = state.info, labels = state.labels || {};
    if (retired || !plain(info) || typeof info.title !== "string" || !(lastScale > 0) ||
        labels.cover_is_pending || coverResult.kind === "loading") return;
    if (coverResult.kind === "failed") {
        firstFrameStatus = Object.freeze({ ready: false, revision, error: "cover" });
        return;
    }
    const expected = revision;
    // Wait for browser paint opportunities after DOM/layout/image updates.
    // loadFinished alone says nothing about the first actual card.
    readyFrameA = requestAnimationFrame(() => {
        readyFrameA = 0;
        readyFrameB = requestAnimationFrame(() => {
            readyFrameB = 0;
            if (retired || expected !== revision || renderDirty || fitDirty) return;
            const image = byId("cover");
            if (state.cover_data_url && (!image.complete || !image.naturalWidth)) {
                queueFirstFrameCheck(); return;
            }
            firstFrameStatus = Object.freeze({ ready: true, revision,
                width: lastCanvasWidth * lastScale, height: lastCanvasHeight * lastScale });
        });
    });
}

function plain(value) { return value && typeof value === "object" && !Array.isArray(value); }
function merge(base, patch) {
    const value = { ...base };
    Object.keys(patch).forEach((key) => {
        if (key === "__proto__" || key === "constructor" || key === "prototype" || key[0] === "_") return;
        value[key] = plain(patch[key]) ? merge(plain(value[key]) ? value[key] : {}, patch[key]) : patch[key];
    });
    return value;
}
function put(id, value) {
    const element = byId(id), text = String(value == null ? "" : value);
    if (element.textContent !== text) element.textContent = text;
}
function attribute(element, name, value) {
    const text = String(value);
    if (element.getAttribute(name) !== text) element.setAttribute(name, text);
}
function schedule() {
    if (!retired && !frame) frame = requestAnimationFrame(flush);
}
function releaseCandidate() {
    if (candidate) { candidate.onload = null; candidate.onerror = null; candidate = null; }
}
function cover(image, labels) {
    if (image !== coverSource) {
        coverSource = image;
        const generation = ++coverGeneration;
        releaseCandidate();
        if (!image) coverResult = { kind: "empty" };
        else if (!/^data:image\/(?:png|jpeg|webp);base64,[a-z0-9+/=]+$/i.test(image)) coverResult = { kind: "failed" };
        else {
            coverResult = { kind: "loading" };
            candidate = new Image();
            candidate.onload = () => {
                if (retired || generation !== coverGeneration) return;
                coverResult = { kind: "ready", image };
                releaseCandidate(); renderDirty = true; schedule();
            };
            candidate.onerror = () => {
                if (retired || generation !== coverGeneration) return;
                coverResult = { kind: "failed" };
                releaseCandidate(); renderDirty = true; schedule();
            };
            candidate.src = image;
        }
    }
    const img = byId("cover"), empty = byId("cover-empty");
    const pending = !!labels.cover_is_pending || coverResult.kind === "loading";
    empty.classList.toggle("cover-pending", pending);
    empty.classList.toggle("cover-load-error", !pending && coverResult.kind === "failed");
    if (pending) {
        empty.hidden = false;
        put("cover-empty", labels.cover_pending || "");
        return;
    }
    if (coverResult.kind === "ready") {
        attribute(img, "src", coverResult.image);
        img.hidden = false;
        empty.hidden = true;
    } else {
        img.hidden = true;
        if (img.hasAttribute("src")) img.removeAttribute("src");
        empty.hidden = false;
        put("cover-empty", coverResult.kind === "failed" ? labels.cover_load_failed || "" : "VS");
    }
}
function paint() {
    const data = state, labels = data.labels || {}, info = data.info || {};
    document.documentElement.classList.toggle("reduce-motion", !!labels.reduce_motion);
    put("preview-label", labels.card_preview || ""); put("preview-help", labels.presentation_only || "");
    put("title", info.title || labels.untitled || ""); attribute(byId("title"), "title", info.title || "");
    put("version", "v" + String(info.version || "1.0").replace(/^v/i, ""));
    put("author", info.author || labels.unknown_author || ""); put("size", data.size_str || "—");
    const languages = Array.isArray(info.language) ? info.language : [];
    const names = languages.map((value) => (labels.language_names || {})[value] || value);
    put("languages", names.slice(0, 3).join(" / ")); attribute(byId("languages"), "title", names.join(" / "));
    put("date", (labels.updated || "") + " " + (info.date || "—"));
    put("description", info.note || labels.no_description || "");
    cover(data.cover_data_url || "", labels);
    const tags = (Array.isArray(info.tags) ? info.tags : []).map((value) => String((labels.tag_names || {})[value] || value));
    const nextTagKey = JSON.stringify(tags);
    if (nextTagKey !== tagKey) {
        tagKey = nextTagKey;
        const nodes = tags.map((value) => { const tag = document.createElement("span"); tag.className = "tag"; tag.textContent = value; return tag; });
        byId("modules").replaceChildren(...nodes);
    }
    [["video", "link_video"], ["wtlive", "link_wtlive"], ["bilibili", "link_bilibili"]].forEach(([id, key]) => {
        const button = byId(id), disabled = !String(info[key] || "").trim();
        if (button.disabled !== disabled) button.disabled = disabled;
        attribute(button, "title", labels.presentation_only || "");
    });
    put("video-label", labels.video || "Video"); put("bilibili-label", labels.bilibili || "Bilibili"); put("load-label", labels.load || "Load");
}
function flush() {
    frame = 0;
    if (retired) return;
    // Read all geometry before DOM/style writes. The card design canvas is fixed.
    let scale, height;
    if (fitDirty) {
        const card = byId("work-card"), box = byId("viewport");
        lastCanvasWidth = card.offsetWidth; lastCanvasHeight = card.offsetHeight;
        scale = Math.min(1, box.clientWidth / lastCanvasWidth);
        height = Math.ceil(lastCanvasHeight * scale);
        fitDirty = false;
    }
    if (renderDirty) { renderDirty = false; paint(); }
    if (scale !== undefined && scale !== lastScale) {
        byId("work-card").style.transform = "scale(" + scale + ")"; lastScale = scale;
    }
    if (height !== undefined && height !== lastHeight) {
        byId("viewport").style.height = height + "px"; lastHeight = height;
    }
    queueFirstFrameCheck();
}
function render(message) {
    if (retired) return;
    try { message = typeof message === "string" ? JSON.parse(message) : message; } catch (_) { return; }
    if (!plain(message)) return;
    const nextRevision = message["_revision"];
    if (Number.isInteger(nextRevision)) {
        // A full snapshot at the same revision may arrive after the initial
        // delta signal while QWebChannel is connecting. It is authoritative.
        if (nextRevision < revision || (nextRevision === revision && !message["_reset"])) return;
        revision = nextRevision;
        state = merge(message["_reset"] ? {} : state, message);
    } else state = merge({}, message); // Explicit standalone snapshots remain supported.
    invalidateFirstFrame(); renderDirty = true; schedule();
}
const observer = new ResizeObserver(() => { fitDirty = true; schedule(); });
observer.observe(byId("viewport"));
window.addEventListener("pagehide", () => {
    retired = true; observer.disconnect();
    invalidateFirstFrame();
    if (frame) cancelAnimationFrame(frame);
    frame = 0; ++coverGeneration; releaseCandidate();
}, { once: true });
window.renderAuthorCard = render;
if (window.qt && window.QWebChannel) new QWebChannel(qt.webChannelTransport, (channel) => {
    const bridge = channel.objects.preview;
    bridge.changed.connect(render); bridge.snapshot(render);
});
schedule();
})();
