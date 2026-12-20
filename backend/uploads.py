import asyncio
import json
import os
import sys
from pathlib import Path

WORKER = """
import json, resource, sys
resource.setrlimit(resource.RLIMIT_AS, (384*1024*1024, 384*1024*1024))
resource.setrlimit(resource.RLIMIT_CPU, (3, 3))
resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
resource.setrlimit(resource.RLIMIT_NOFILE, (32, 32))
from backend.intake import extract_jd, MAX_BYTES
try:
    print(json.dumps({'text': extract_jd('job'+sys.argv[1], sys.stdin.buffer.read(MAX_BYTES+1))}))
except Exception:
    print(json.dumps({'error': 'This document could not be read safely. Paste the job text instead.'}))
    sys.exit(1)
"""


async def extract_upload(filename, data, slots):
    from backend.intake import MAX_BYTES, MAX_TEXT

    suffix = Path(filename).suffix.lower()
    if suffix not in {".txt", ".pdf", ".docx"} or not data or len(data) > MAX_BYTES:
        raise ValueError("Attach a readable PDF, DOCX or TXT under 2 MiB, or paste the job text.")
    process = None
    try:
        async with asyncio.timeout(6), slots:
            process = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                WORKER,
                suffix,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=Path(__file__).parent.parent,
                env={"PATH": os.environ.get("PATH", ""), "LANG": "C.UTF-8"},
            )
            output, _ = await process.communicate(data)
            result = json.loads(output)
            text = result.get("text")
            if process.returncode or not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT:
                raise ValueError("This document could not be read safely. Paste the job text instead.")
            return text
    except (TimeoutError, OSError, json.JSONDecodeError):
        raise ValueError(
            "Document parsing was unavailable or exceeded its limits. Paste the job text instead."
        ) from None
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()
