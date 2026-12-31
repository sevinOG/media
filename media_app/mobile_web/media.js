// Mobile Media Studio extension screen (/ext/media/media.js).
// Tabs: Library (thumbnails, upload, preview/play, delete-with-confirm), Jobs (progress + cancel), EDL Review (approve/reject).

import { el } from "/js/dom.js";
import { state } from "/js/state.js";

const VIDEO_EXT_RE = /.(mp4|webm|mov|mkv|avi|m4v)$/i;
const AUDIO_EXT_RE = /.(mp3|wav|ogg|m4a|flac)$/i;
const IMAGE_EXT_RE = /.(jpe?g|png|webp|gif)$/i;

function mediaCategory(item) {
  const k = String((item && item.kind) || "").toLowerCase();
  const name = String((item && item.name) || "");
  if (k === "video" || k === "clip" || k === "render" || VIDEO_EXT_RE.test(name)) return "video";
  if (k === "audio" || AUDIO_EXT_RE.test(name)) return "audio";
  if (k === "image" || k === "sheet" || IMAGE_EXT_RE.test(name)) return "image";
  return "image";
}

function fmtDur(sec) {
  const s = Math.max(0, Math.round(Number(sec || 0)));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${m}:${String(r).padStart(2, "0")}`;
}

function fmtSize(bytes) {
  const n = Number(bytes || 0);
  if (n >= 1024 * 1024) return `${(n / (1024 * 1024)).toFixed(1)} MB`;
  if (n >= 1024) return `${Math.round(n / 1024)} KB`;
  return `${n} B`;
}

function authedUrl(path) {
  const base = (state.serverUrl || "").replace(/\/+$/, "");
  const full = `${base}${path}`;
  if (!state.token) return full;
  const sep = full.includes("?") ? "&" : "?";
  return `${full}${sep}token=${encodeURIComponent(state.token)}`;
}

async function apiReq(method, path, body) {
  const base = (state.serverUrl || "").replace(/\/+$/, "");
  const headers = {};
  if (state.token) headers.Authorization = `Bearer ${state.token}`;
  const opts = { method, headers };
  if (body instanceof FormData) {
    opts.body = body;
  } else if (body !== undefined) {
    headers["Content-Type"] = "application/json";
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(`${base}${path}`, opts);
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.message || `HTTP ${res.status}`);
  return data;
}

export function mount(parent, ctx) {
  return mountMedia(parent, ctx || {});
}

export function mountMedia(parent, _ctx) {
  const screen = el("section", { class: "screen media-screen" });
  let alive = true;
  let activeTab = "library";
  let kindFilter = "all";
  let pollTimer = null;

  const fileInput = el("input", { type: "file", accept: "video/*,audio/*,image/*", hidden: true });
  const uploadBtn = el("button", { class: "media-accent-btn", type: "button", text: "+ Upload" });
  uploadBtn.addEventListener("click", () => fileInput.click());
  fileInput.addEventListener("change", async () => {
    const file = fileInput.files && fileInput.files[0];
    if (!file) return;
    uploadBtn.disabled = true;
    uploadBtn.textContent = "Uploading…";
    try {
      const form = new FormData();
      form.append("file", file, file.name);
      await apiReq("POST", "/api/v1/media-lib/upload", form);
      await loadActive();
    } catch (err) {
      statusNote.textContent = err && err.message ? err.message : "Upload failed";
    } finally {
      uploadBtn.disabled = false;
      uploadBtn.textContent = "+ Upload";
      fileInput.value = "";
    }
  });

  const hdr = el("div", { class: "media-hdr" }, [
    el("div", {}, [
      el("h2", { class: "screen-title", text: "Media Studio" }),
      el("p", { class: "media-sub", text: "Standalone library, ffmpeg jobs & EDL review" }),
    ]),
    uploadBtn,
    fileInput,
  ]);

  const statusNote = el("div", { class: "media-note" });

  const seg = el("div", { class: "media-seg" });
  const tabBtns = {};
  for (const [id, label] of [["library", "Library"], ["jobs", "Jobs"], ["edls", "EDL Review"]]) {
    const btn = el("button", { type: "button", class: id === activeTab ? "media-seg-btn active" : "media-seg-btn", text: label });
    btn.addEventListener("click", () => {
      activeTab = id;
      for (const [k, b] of Object.entries(tabBtns)) b.classList.toggle("active", k === activeTab);
      loadActive();
    });
    tabBtns[id] = btn;
    seg.append(btn);
  }

  const body = el("div", { class: "media-body" });
  const modalRoot = el("div", { class: "media-modal-backdrop", hidden: true });
  modalRoot.addEventListener("click", (e) => { if (e.target === modalRoot) closeModal(); });

  function closeModal() {
    for (const m of modalRoot.querySelectorAll("video, audio")) {
      try { m.pause(); m.removeAttribute("src"); m.load(); } catch {}
    }
    modalRoot.hidden = true;
    modalRoot.replaceChildren();
  }

  function openPreview(item) {
    const box = el("div", { class: "media-modal" });
    box.append(el("div", { class: "media-modal-title", text: item.name || item.id }));
    const fileUrl = authedUrl(`/api/v1/media-lib/items/${encodeURIComponent(item.id)}/file`);
    const thumbUrl = authedUrl(`/api/v1/media-lib/items/${encodeURIComponent(item.id)}/thumb`);
    const cat = mediaCategory(item);
    let node;
    if (cat === "video") {
      node = el("video", {
        class: "media-preview-el",
        src: fileUrl,
        poster: thumbUrl,
        controls: true,
        playsinline: true,
        preload: "metadata",
      });
      node.setAttribute("playsinline", "");
    } else if (cat === "audio") {
      node = el("audio", { class: "media-preview-el", src: fileUrl, controls: true, preload: "metadata" });
    } else {
      node = el("img", { class: "media-preview-el", src: fileUrl, alt: item.name || "" });
    }
    box.append(node);
    const closeBtn = el("button", { type: "button", class: "media-subtle-btn", text: "Close" });
    closeBtn.addEventListener("click", closeModal);
    box.append(el("div", { class: "media-actions" }, [closeBtn]));
    modalRoot.replaceChildren(box);
    modalRoot.hidden = false;
  }

  async function loadLibrary() {
    const filters = el("div", { class: "media-filters" });
    for (const [k, label] of [["all", "All"], ["video", "Video"], ["audio", "Audio"], ["image", "Image"], ["sheet", "Sheets"]]) {
      const chip = el("button", { type: "button", class: k === kindFilter ? "media-chip active" : "media-chip", text: label });
      chip.addEventListener("click", () => { kindFilter = k; loadLibrary(); });
      filters.append(chip);
    }
    const grid = el("div", { class: "media-grid" });
    body.replaceChildren(filters, grid);
    try {
      const res = await apiReq("GET", `/api/v1/media-lib/items?kind=${encodeURIComponent(kindFilter)}`);
      if (!alive || activeTab !== "library") return;
      statusNote.textContent = "";
      const items = res.items || [];
      if (!items.length) {
        grid.replaceWith(el("div", { class: "media-empty", text: "No media items yet. Tap + Upload to add clips." }));
        return;
      }
      for (const item of items) {
        const card = el("div", { class: "media-card" });
        const thumb = el("div", { class: "media-thumb" });
        thumb.style.cursor = "pointer";
        thumb.addEventListener("click", () => openPreview(item));
        const cat = mediaCategory(item);
        const thumbUrl = authedUrl(`/api/v1/media-lib/items/${encodeURIComponent(item.id)}/thumb`);
        const fileUrl = authedUrl(`/api/v1/media-lib/items/${encodeURIComponent(item.id)}/file`);
        if (cat === "video" || cat === "image") {
          const img = el("img", { src: thumbUrl, alt: item.name || "", loading: "lazy" });
          if (cat === "video") {
            img.addEventListener("error", () => {
              if (!alive || !img.isConnected) return;
              const fallback = el("video", {
                src: `${fileUrl}#t=0.1`,
                muted: true,
                playsinline: true,
                preload: "metadata",
              });
              fallback.muted = true;
              fallback.setAttribute("playsinline", "");
              img.replaceWith(fallback);
            }, { once: true });
          }
          thumb.append(img);
        } else {
          thumb.append(el("span", { class: "media-pill", text: "AUDIO" }));
        }
        const pills = el("div", { class: "media-pills" }, [
          el("span", { class: "media-pill", text: String(item.kind || "media").toUpperCase() }),
        ]);
        if (item.duration) pills.append(el("span", { class: "media-pill", text: fmtDur(item.duration) }));
        if (item.qa_passed === true) pills.append(el("span", { class: "media-pill ok", text: "QA PASS" }));
        const prevBtn = el("button", { type: "button", class: "media-subtle-btn", text: "Preview" });
        prevBtn.addEventListener("click", () => openPreview(item));
        const delBtn = el("button", { type: "button", class: "media-danger-btn", text: "Delete" });
        delBtn.addEventListener("click", async () => {
          if (!window.confirm(`Delete "${item.name}"?`)) return;
          try {
            await apiReq("DELETE", `/api/v1/media-lib/items/${encodeURIComponent(item.id)}`);
            loadLibrary();
          } catch (err) {
            statusNote.textContent = err && err.message ? err.message : "Delete failed";
          }
        });
        card.append(
          thumb,
          el("div", { class: "media-card-name", text: item.name || item.id }),
          pills,
          el("div", { class: "media-meta", text: `${item.width || 0}×${item.height || 0} · ${fmtSize(item.size_bytes)}` }),
          el("div", { class: "media-actions" }, [prevBtn, delBtn]),
        );
        grid.append(card);
      }
    } catch (err) {
      statusNote.textContent = err && err.message ? err.message : "Media Studio is offline";
    }
  }

  async function loadJobs() {
    const stack = el("div", { class: "media-stack" });
    body.replaceChildren(stack);
    try {
      const res = await apiReq("GET", "/api/v1/media-lib/jobs");
      if (!alive || activeTab !== "jobs") return;
      statusNote.textContent = "";
      const jobs = res.jobs || [];
      if (!jobs.length) {
        stack.replaceWith(el("div", { class: "media-empty", text: "No render jobs yet." }));
        return;
      }
      for (const j of jobs) {
        const pct = Math.max(0, Math.min(100, Math.round(Number(j.progress || 0) * 100)));
        const card = el("div", { class: "media-card" }, [
          el("div", { class: "media-row-between" }, [
            el("div", { class: "media-card-name", text: j.title || j.job_id }),
            el("span", { class: j.status === "completed" ? "media-pill ok" : "media-pill", text: String(j.status || "").toUpperCase() }),
          ]),
          el("div", { class: "media-bar" }, [el("div", { class: "media-bar-fill", style: `width:${pct}%` })]),
          el("div", { class: "media-meta", text: `${j.stage || ""} · ${pct}%${j.message ? " · " + j.message : ""}` }),
        ]);
        if (j.status === "queued" || j.status === "running") {
          const cancelBtn = el("button", { type: "button", class: "media-danger-btn", text: "Cancel" });
          cancelBtn.addEventListener("click", async () => {
            await apiReq("POST", `/api/v1/media-lib/jobs/${encodeURIComponent(j.job_id)}/cancel`);
            loadJobs();
          });
          card.append(el("div", { class: "media-actions" }, [cancelBtn]));
        }
        stack.append(card);
      }
    } catch (err) {
      statusNote.textContent = err && err.message ? err.message : "Media Studio is offline";
    }
  }

  async function loadEdls() {
    const stack = el("div", { class: "media-stack" });
    body.replaceChildren(stack);
    try {
      const res = await apiReq("GET", "/api/v1/media-lib/edls");
      if (!alive || activeTab !== "edls") return;
      statusNote.textContent = "";
      const edls = res.edls || [];
      if (!edls.length) {
        stack.replaceWith(el("div", { class: "media-empty", text: "No edit plans waiting for review." }));
        return;
      }
      for (const edl of edls) {
        const card = el("div", { class: "media-card" }, [
          el("div", { class: "media-row-between" }, [
            el("div", { class: "media-card-name", text: edl.title || edl.id }),
            el("span", { class: "media-pill warn", text: String(edl.status || "draft").toUpperCase() }),
          ]),
          el("div", { class: "media-meta", text: `${(edl.clips || []).length} clips · style: ${edl.style || "generic"}` }),
        ]);
        if (edl.status === "pending_approval" || edl.status === "draft") {
          const appBtn = el("button", { type: "button", class: "media-accent-btn", text: "Approve & Render" });
          appBtn.addEventListener("click", async () => {
            await apiReq("POST", `/api/v1/media-lib/edls/${encodeURIComponent(edl.id)}/approve`, {});
            loadEdls();
          });
          const rejBtn = el("button", { type: "button", class: "media-danger-btn", text: "Reject" });
          rejBtn.addEventListener("click", async () => {
            await apiReq("POST", `/api/v1/media-lib/edls/${encodeURIComponent(edl.id)}/reject`);
            loadEdls();
          });
          card.append(el("div", { class: "media-actions" }, [rejBtn, appBtn]));
        }
        stack.append(card);
      }
    } catch (err) {
      statusNote.textContent = err && err.message ? err.message : "Media Studio is offline";
    }
  }

  async function loadActive() {
    if (activeTab === "library") return loadLibrary();
    if (activeTab === "jobs") return loadJobs();
    return loadEdls();
  }

  screen.append(hdr, statusNote, seg, body, modalRoot);
  parent.append(screen);
  loadActive();
  pollTimer = setInterval(() => { if (alive && activeTab === "jobs") loadJobs(); }, 3000);

  return {
    destroy() {
      alive = false;
      if (pollTimer) clearInterval(pollTimer);
    },
  };
}
