from fastapi import FastAPI, UploadFile, File, Request
from fastapi.responses import HTMLResponse, FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

import json
import os
import uuid
import zipfile
from pathlib import Path
from io import BytesIO

from docx import Document  # from python-docx

app = FastAPI()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DATA_DIR.mkdir(exist_ok=True)

# In-memory index of batches (simple demo approach)
BATCH_STORE = {}  # batch_id -> {"dir": Path, "files": [str], "zip_path": Path}


def extract_text_from_docx_bytes(content: bytes) -> str:
    doc = Document(BytesIO(content))
    return "\n".join(p.text for p in doc.paragraphs)


def extract_json_objects_from_text(text: str):
    """Scan text, find balanced {...} blocks, parse as JSON if possible."""
    objects = []
    depth = 0
    start = None

    for i, ch in enumerate(text):
        if ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
            if depth == 0 and start is not None:
                candidate = text[start : i + 1]
                try:
                    obj = json.loads(candidate)
                    objects.append(obj)
                except json.JSONDecodeError:
                    # Not valid JSON – ignore
                    pass
                start = None

    return objects


def create_batch(json_objects):
    batch_id = uuid.uuid4().hex
    batch_dir = DATA_DIR / batch_id
    files_dir = batch_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []

    for idx, obj in enumerate(json_objects, start=1):
        base_name = str(obj.get("id", f"obj_{idx:04d}"))
        safe_name = "".join(c if c.isalnum() or c in ("-", "_") else "_" for c in base_name)
        filename = f"{safe_name}.json"
        out_path = files_dir / filename

        with out_path.open("w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

        saved_files.append(filename)

    # Create zip
    zip_path = batch_dir / "json_batch.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fname in saved_files:
            file_path = files_dir / fname
            zf.write(file_path, arcname=fname)

    BATCH_STORE[batch_id] = {
        "dir": batch_dir,
        "files": saved_files,
        "zip_path": zip_path,
    }

    return batch_id


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    # Simple upload page + list of existing batches
    batch_list_html = ""
    if BATCH_STORE:
        batch_list_html += "<h2>Existing Batches</h2><ul>"
        for bid, meta in BATCH_STORE.items():
            batch_list_html += f'<li><a href="/batches/{bid}">{bid}</a></li>'
        batch_list_html += "</ul>"

    return f"""
    <html>
      <head>
        <title>JSON Extractor</title>
      </head>
      <body>
        <h1>Upload file to extract JSON objects</h1>
        <form action="/upload" method="post" enctype="multipart/form-data">
            <input type="file" name="file" required/>
            <button type="submit">Upload & Extract</button>
        </form>
        {batch_list_html}
      </body>
    </html>
    """


@app.post("/upload", response_class=HTMLResponse)
async def upload(file: UploadFile = File(...)):
    content = await file.read()
    filename = file.filename or ""

    # Extract text depending on file type
    if filename.lower().endswith(".docx"):
        text = extract_text_from_docx_bytes(content)
    else:
        text = content.decode("utf-8", errors="ignore")

    json_objects = extract_json_objects_from_text(text)

    if not json_objects:
        return """
        <html>
          <body>
            <h1>No valid JSON objects found.</h1>
            <a href="/">Back</a>
          </body>
        </html>
        """

    batch_id = create_batch(json_objects)
    meta = BATCH_STORE[batch_id]

    files_html = "<ul>"
    for fname in meta["files"]:
        files_html += f'<li><a href="/batches/{batch_id}/files/{fname}">{fname}</a></li>'
    files_html += "</ul>"

    return f"""
    <html>
      <body>
        <h1>Extracted {len(meta["files"])} JSON file(s)</h1>
        <p>Batch ID: {batch_id}</p>
        <h2>Browse JSON files</h2>
        {files_html}
        <h2>Download all as ZIP</h2>
        <a href="/batches/{batch_id}/download">Download ZIP</a><br><br>
        <a href="/">Back</a>
      </body>
    </html>
    """


@app.get("/batches/{batch_id}", response_class=HTMLResponse)
async def view_batch(batch_id: str):
    meta = BATCH_STORE.get(batch_id)
    if not meta:
        return HTMLResponse(
            f"<h1>Batch {batch_id} not found.</h1><a href='/'>Back</a>",
            status_code=404,
        )

    files_html = "<ul>"
    for fname in meta["files"]:
        files_html += f'<li><a href="/batches/{batch_id}/files/{fname}">{fname}</a></li>'
    files_html += "</ul>"

    return f"""
    <html>
      <body>
        <h1>Batch {batch_id}</h1>
        <h2>JSON files</h2>
        {files_html}
        <h2>Download all as ZIP</h2>
        <a href="/batches/{batch_id}/download">Download ZIP</a><br><br>
        <a href="/">Back</a>
      </body>
    </html>
    """


@app.get("/batches/{batch_id}/files/{filename}", response_class=HTMLResponse)
async def view_json_file(batch_id: str, filename: str):
    meta = BATCH_STORE.get(batch_id)
    if not meta:
        return HTMLResponse(
            f"<h1>Batch {batch_id} not found.</h1><a href='/'>Back</a>",
            status_code=404,
        )

    file_path = meta["dir"] / "files" / filename
    if not file_path.exists():
        return HTMLResponse(
            f"<h1>File {filename} not found in batch {batch_id}.</h1><a href='/batches/{batch_id}'>Back</a>",
            status_code=404,
        )

    with file_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    pretty = json.dumps(data, ensure_ascii=False, indent=2)

    return f"""
    <html>
      <body>
        <h1>{filename}</h1>
        <pre>{pretty}</pre>
        <a href="/batches/{batch_id}">Back to batch</a>
      </body>
    </html>
    """


@app.get("/batches/{batch_id}/download")
async def download_zip(batch_id: str):
    meta = BATCH_STORE.get(batch_id)
    if not meta:
        return PlainTextResponse("Batch not found", status_code=404)

    zip_path = meta["zip_path"]
    if not zip_path.exists():
        return PlainTextResponse("ZIP not found", status_code=404)

    return FileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"{batch_id}_json_files.zip",
    )
