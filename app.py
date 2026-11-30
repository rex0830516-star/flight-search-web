"""
直航特價機票查詢網站（多人共用）
- 首頁填條件 → 按「查詢」→ 新分頁顯示即時進度與結果
- 部署：Render（gunicorn app:app，單一 worker、多執行緒）
"""
import os
import threading
import time
import uuid
from collections import defaultdict, deque

from flask import Flask, abort, jsonify, render_template, request

import search

app = Flask(__name__)
app.json.sort_keys = False   # 保持機場清單原本的順序（日本、韓國、中國、泰國）
app.jinja_env.policies["json.dumps_kwargs"] = {"sort_keys": False}

JOB_TTL = 2 * 3600            # 結果保留 2 小時（網址可分享）
MAX_ACTIVE = int(os.environ.get("MAX_ACTIVE", "3"))     # 全站同時執行的查詢數
PER_IP_HOURLY = int(os.environ.get("PER_IP_HOURLY", "20"))

jobs = {}
jobs_lock = threading.Lock()
slots = threading.Semaphore(MAX_ACTIVE)
ip_log = defaultdict(deque)


def client_ip():
    return (request.headers.get("X-Forwarded-For") or request.remote_addr or "?").split(",")[0].strip()


def cleanup():
    now = time.time()
    with jobs_lock:
        for k in [k for k, j in jobs.items() if now - j["created"] > JOB_TTL]:
            jobs.pop(k, None)


def worker(q, job):
    job["status"] = "queued"
    job["stage"] = "排隊中（目前查詢的人較多）"
    with slots:
        job["status"] = "running"
        job["stage"] = "開始查詢"
        try:
            search.run_search(q, job)
        except Exception as e:  # noqa: BLE001
            job["status"] = "error"
            job["stage"] = "查詢失敗"
            job["notes"].append(f"發生錯誤：{e}")
        job["finished"] = time.time()


@app.get("/")
def index():
    return render_template(
        "index.html",
        origins=search.ORIGINS, airports=search.AIRPORTS,
        gf_max=search.GF_MAX_QUERIES, tp_enabled=bool(search.TP_TOKEN),
    )


@app.post("/api/search")
def api_search():
    cleanup()
    try:
        q = search.Query.from_form(request.form)
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400

    ip = client_ip()
    log = ip_log[ip]
    now = time.time()
    while log and now - log[0] > 3600:
        log.popleft()
    if len(log) >= PER_IP_HOURLY:
        return jsonify(ok=False, error="查詢太頻繁了，請一小時後再試"), 429
    log.append(now)

    jid = uuid.uuid4().hex[:10]
    job = {"id": jid, "created": now, "status": "queued", "stage": "準備中", "done": 0, "total": 0,
           "results": [], "notes": [], "query": q.summary()}
    with jobs_lock:
        jobs[jid] = job
    threading.Thread(target=worker, args=(q, job), daemon=True).start()
    return jsonify(ok=True, id=jid, url=f"/r/{jid}")


@app.get("/r/<jid>")
def result_page(jid):
    return render_template("result.html", jid=jid, names=search.AIRPORT_NAME, countries=search.AIRPORT_COUNTRY)


@app.get("/api/job/<jid>")
def api_job(jid):
    job = jobs.get(jid)
    if not job:
        abort(404)
    out = {k: job[k] for k in ("id", "status", "stage", "done", "total", "results", "notes", "query")}
    out["coverage"] = job.get("coverage")
    return jsonify(out)


@app.get("/healthz")
def healthz():
    return "ok"


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")), debug=False, threaded=True)
