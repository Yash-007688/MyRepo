from __future__ import annotations

import os
from flask import Flask, render_template, request, redirect, url_for, flash

from download import download_audio, resolve_query_to_url

app = Flask(__name__)
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev")


@app.get("/")
def index():
    return render_template("index.html")


@app.post("/download")
def trigger_download():
    query = request.form.get("query", "").strip()
    out_dir = request.form.get("out", "").strip()
    url = request.form.get("url", "").strip()
    fmt = request.form.get("format", "mp3").strip().lower() or "mp3"

    if not out_dir:
        flash("Output directory is required", "error")
        return redirect(url_for("index"))

    os.makedirs(out_dir, exist_ok=True)

    target = url or query
    if not target:
        flash("Provide a direct URL or a search query.", "error")
        return redirect(url_for("index"))

    # Resolve query to a playable URL if needed
    if not target.startswith("http"):
        resolved = resolve_query_to_url(target)
        if not resolved:
            flash("Could not resolve query to a playable link.", "error")
            return redirect(url_for("index"))
        target = resolved

    final_path = download_audio(target, out_dir, audio_format=fmt)
    if not final_path:
        flash("Download failed.", "error")
    else:
        flash(f"Saved to: {final_path}", "success")

    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)))
