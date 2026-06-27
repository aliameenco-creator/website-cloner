"""
Local web interface for the website cloner.

Run:  python app.py
Then open http://127.0.0.1:5000 in your browser.

Enter a URL, pick options, click Clone. Live progress streams to the page,
and when it's done you get a one-click ZIP download of the cloned site.
"""

import os
import io
import time
import shutil
import zipfile
import threading
from datetime import datetime

from flask import (
    Flask, request, jsonify, send_file, render_template_string, Response,
)

from cloner import WebsiteCloner, PLAYWRIGHT_AVAILABLE

app = Flask(__name__)

OUTPUT_ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "cloned_sites")
os.makedirs(OUTPUT_ROOT, exist_ok=True)

# In-memory registry of clone jobs: job_id -> job dict.
JOBS = {}


def _new_job_id():
    return datetime.now().strftime("%Y%m%d_%H%M%S_") + str(int(time.time() * 1000) % 1000)


def _run_job(job_id, params):
    job = JOBS[job_id]
    job["status"] = "running"

    def log(msg):
        job["logs"].append(msg)
        if len(job["logs"]) > 5000:
            job["logs"] = job["logs"][-3000:]

    try:
        cloner = WebsiteCloner(
            start_url=params["url"],
            output_dir=job["output_dir"],
            max_pages=params["max_pages"],
            same_domain_only=params["same_domain_only"],
            render_js=params["render_js"],
            delay=params["delay"],
            log_callback=log,
        )
        stats = cloner.clone()
        job["stats"] = stats
        job["status"] = "done"
    except Exception as e:
        job["logs"].append(f"FATAL: {e}")
        job["status"] = "error"
        job["error"] = str(e)


@app.route("/")
def index():
    return render_template_string(PAGE, playwright=PLAYWRIGHT_AVAILABLE)


@app.route("/start", methods=["POST"])
def start():
    data = request.get_json(force=True)
    url = (data.get("url") or "").strip()
    if not url:
        return jsonify({"error": "Please enter a URL."}), 400

    job_id = _new_job_id()
    output_dir = os.path.join(OUTPUT_ROOT, job_id)

    JOBS[job_id] = {
        "id": job_id,
        "url": url,
        "output_dir": output_dir,
        "status": "queued",
        "logs": [],
        "stats": {},
        "error": None,
    }

    params = {
        "url": url,
        "max_pages": int(data.get("max_pages", 200)),
        "same_domain_only": bool(data.get("same_domain_only", True)),
        "render_js": bool(data.get("render_js", False)),
        "delay": float(data.get("delay", 0.0)),
    }

    t = threading.Thread(target=_run_job, args=(job_id, params), daemon=True)
    t.start()
    return jsonify({"job_id": job_id})


@app.route("/status/<job_id>")
def status(job_id):
    job = JOBS.get(job_id)
    if not job:
        return jsonify({"error": "Unknown job"}), 404
    return jsonify({
        "status": job["status"],
        "logs": job["logs"][-300:],
        "stats": job["stats"],
        "error": job["error"],
    })


@app.route("/download/<job_id>")
def download(job_id):
    job = JOBS.get(job_id)
    if not job or not os.path.isdir(job["output_dir"]):
        return "Not found", 404

    # Zip the cloned folder into memory and stream it back.
    mem = io.BytesIO()
    with zipfile.ZipFile(mem, "w", zipfile.ZIP_DEFLATED) as zf:
        for root, _, files in os.walk(job["output_dir"]):
            for fname in files:
                full = os.path.join(root, fname)
                arc = os.path.relpath(full, job["output_dir"])
                zf.write(full, arc)
    mem.seek(0)
    safe_name = job["url"].replace("https://", "").replace("http://", "")
    safe_name = "".join(c if c.isalnum() else "_" for c in safe_name)[:50]
    return send_file(
        mem,
        mimetype="application/zip",
        as_attachment=True,
        download_name=f"{safe_name}_clone.zip",
    )


PAGE = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Website Cloner</title>
<style>
  * { box-sizing: border-box; }
  body {
    font-family: -apple-system, Segoe UI, Roboto, sans-serif;
    background: #0f172a; color: #e2e8f0; margin: 0; padding: 2rem;
  }
  .wrap { max-width: 820px; margin: 0 auto; }
  h1 { font-size: 1.6rem; margin: 0 0 .3rem; }
  .sub { color: #94a3b8; margin: 0 0 1.5rem; }
  .card { background: #1e293b; border: 1px solid #334155; border-radius: 12px;
          padding: 1.5rem; margin-bottom: 1.25rem; }
  label { display: block; font-size: .85rem; color: #cbd5e1; margin: .8rem 0 .3rem; }
  input[type=text], input[type=number] {
    width: 100%; padding: .7rem .8rem; border-radius: 8px;
    border: 1px solid #475569; background: #0f172a; color: #e2e8f0; font-size: 1rem;
  }
  .row { display: flex; gap: 1.5rem; flex-wrap: wrap; align-items: center; margin-top: .8rem; }
  .check { display: flex; align-items: center; gap: .5rem; font-size: .9rem; color: #cbd5e1; }
  button {
    margin-top: 1.2rem; padding: .8rem 1.4rem; border: none; border-radius: 8px;
    background: #6366f1; color: white; font-size: 1rem; font-weight: 600; cursor: pointer;
  }
  button:disabled { background: #475569; cursor: not-allowed; }
  button.dl { background: #22c55e; }
  .stats { display: flex; gap: 1.5rem; margin: 1rem 0; }
  .stat { background: #0f172a; border: 1px solid #334155; border-radius: 8px;
          padding: .6rem 1rem; flex: 1; text-align: center; }
  .stat b { display: block; font-size: 1.4rem; }
  .stat span { font-size: .75rem; color: #94a3b8; }
  #log { background: #020617; border: 1px solid #334155; border-radius: 8px;
         padding: 1rem; height: 320px; overflow-y: auto; font-family: Consolas, monospace;
         font-size: .8rem; white-space: pre-wrap; color: #94f9c5; }
  .hidden { display: none; }
  .warn { color: #fbbf24; font-size: .8rem; margin-top: .3rem; }
  .badge { font-size: .7rem; background: #334155; padding: .15rem .5rem; border-radius: 99px; }
</style>
</head>
<body>
<div class="wrap">
  <h1>🌐 Website Cloner</h1>
  <p class="sub">Download an entire website for offline use — exact HTML, CSS, fonts, images and JS.</p>

  <div class="card">
    <label>Website URL</label>
    <input type="text" id="url" placeholder="https://example.com" autocomplete="off">

    <div class="row">
      <div>
        <label>Max pages</label>
        <input type="number" id="maxPages" value="200" min="1" max="5000" style="width:120px">
      </div>
      <div>
        <label>Delay between pages (sec)</label>
        <input type="number" id="delay" value="0" min="0" step="0.1" style="width:120px">
      </div>
    </div>

    <div class="row">
      <label class="check"><input type="checkbox" id="sameDomain" checked> Stay on the same domain</label>
      <label class="check">
        <input type="checkbox" id="renderJs" {{ '' if playwright else 'disabled' }}>
        Render JavaScript (for React/Vue sites)
        <span class="badge">{{ 'available' if playwright else 'install Playwright' }}</span>
      </label>
    </div>
    {% if not playwright %}
    <div class="warn">JavaScript rendering needs Playwright. Run: pip install playwright &amp;&amp; playwright install chromium</div>
    {% endif %}

    <button id="startBtn">Clone Website</button>
  </div>

  <div class="card hidden" id="progressCard">
    <div class="stats">
      <div class="stat"><b id="sPages">0</b><span>PAGES</span></div>
      <div class="stat"><b id="sAssets">0</b><span>ASSETS</span></div>
      <div class="stat"><b id="sErrors">0</b><span>ERRORS</span></div>
    </div>
    <div id="log"></div>
    <button id="dlBtn" class="dl hidden">⬇ Download cloned site (.zip)</button>
  </div>
</div>

<script>
let jobId = null;
let poll = null;

const $ = (id) => document.getElementById(id);

$("startBtn").addEventListener("click", async () => {
  const url = $("url").value.trim();
  if (!url) { alert("Enter a URL first."); return; }

  $("startBtn").disabled = true;
  $("startBtn").textContent = "Cloning…";
  $("progressCard").classList.remove("hidden");
  $("dlBtn").classList.add("hidden");
  $("log").textContent = "";

  const res = await fetch("/start", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      url,
      max_pages: parseInt($("maxPages").value || "200"),
      delay: parseFloat($("delay").value || "0"),
      same_domain_only: $("sameDomain").checked,
      render_js: $("renderJs").checked,
    }),
  });
  const data = await res.json();
  if (data.error) { alert(data.error); resetBtn(); return; }
  jobId = data.job_id;
  poll = setInterval(checkStatus, 1000);
});

async function checkStatus() {
  if (!jobId) return;
  const res = await fetch("/status/" + jobId);
  const d = await res.json();

  $("sPages").textContent = d.stats.pages || 0;
  $("sAssets").textContent = d.stats.assets || 0;
  $("sErrors").textContent = d.stats.errors || 0;

  const log = $("log");
  log.textContent = (d.logs || []).join("\n");
  log.scrollTop = log.scrollHeight;

  if (d.status === "done" || d.status === "error") {
    clearInterval(poll);
    resetBtn();
    if (d.status === "done") {
      $("dlBtn").classList.remove("hidden");
      $("dlBtn").onclick = () => window.location = "/download/" + jobId;
    }
  }
}

function resetBtn() {
  $("startBtn").disabled = false;
  $("startBtn").textContent = "Clone Website";
}
</script>
</body>
</html>
"""


if __name__ == "__main__":
    print("=" * 55)
    print("  Website Cloner running at:  http://127.0.0.1:5000")
    print("  Press CTRL+C to stop.")
    print("=" * 55)
    app.run(host="127.0.0.1", port=5000, debug=False, threaded=True)
