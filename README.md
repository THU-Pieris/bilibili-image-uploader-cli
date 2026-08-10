# Bilibili Image Uploader CLI

A standalone Windows-friendly command-line tool that validates local images,
uploads their original bytes to Bilibili, saves the returned HTTPS URLs, and
checks that each URL can be loaded from an external site without your Bilibili
cookies.

This project contains no MCP, LLM, browser automation, or blog-repository code.

> [!WARNING]
> The upload endpoint is an undocumented Bilibili web endpoint, not a supported
> general-purpose image-hosting API. It can change, reject automation, remove
> files, or affect an account without notice. Keep the original image and do not
> treat the returned URL as guaranteed permanent storage.

## What it does

- Uploads JPEG, PNG, GIF, and WebP without resizing or re-encoding.
- Accepts individual files, folders, or a mixture of both. Folder scanning is
  deterministic and non-recursive.
- Validates the file's real bytes, extension, dimensions, decoded pixel count,
  size, and SHA-256 before making a network request.
- Stores `SESSDATA` and `bili_jct` in the operating-system credential store.
  On Windows, `keyring` uses Windows Credential Manager.
- Never accepts credentials as command-line arguments.
- Uses a fixed HTTPS Bilibili API host, verifies TLS, and refuses redirects for
  authenticated requests.
- Parses Bilibili's numeric API status instead of relying on HTTP 200.
- Verifies the returned image URL with a separate client that has no Bilibili
  cookies and sends an external Referer.
- Retries transient upload failures per image and continues the rest of a batch.
- Saves a detailed JSON report and a plain one-URL-per-line text file for every
  upload command.
- Writes no upload history, cache, or sidecar files next to your images.

## Install

Python 3.10 or newer is required. From PowerShell:

```powershell
cd C:\path\to\bilibili-image-uploader-cli
powershell -ExecutionPolicy Bypass -File .\install.ps1
.\bili-img.cmd --help
```

The installer creates an isolated `.venv` inside this tool's folder and does
not install dependencies globally.

## Configure authentication

1. Sign in at <https://www.bilibili.com/> in Chrome.
2. Open Developer Tools (`F12`).
3. Open **Application** → **Cookies** → `https://www.bilibili.com`.
4. Copy the **Value** of `SESSDATA` and `bili_jct`.
5. Run:

```powershell
.\bili-img.cmd auth set
```

Paste each value at its hidden prompt. Paste only the value, not the cookie name
or a complete `Cookie:` header. Nothing is echoed to the terminal.

Check the saved values with a read-only Bilibili request:

```powershell
.\bili-img.cmd auth status
.\bili-img.cmd auth check
```

Remove saved credentials:

```powershell
.\bili-img.cmd auth clear
```

For temporary automation, both environment variables may be set in the current
process. They override Credential Manager and must always be supplied together:

```powershell
$env:BILIBILI_SESSDATA = "..."
$env:BILIBILI_BILI_JCT = "..."
.\bili-img.cmd upload C:\path\to\picture.png
```

Avoid permanent machine-wide environment variables for session cookies.

## Upload

Print only the URL on stdout, which is convenient for PowerShell pipelines:

```powershell
.\bili-img.cmd upload "C:\path with spaces\picture.png"
```

Generate a Markdown image reference:

```powershell
.\bili-img.cmd upload .\picture.webp --format markdown --alt "Article cover"
```

Upload several images sequentially. Use `--format json` to suppress URL output
on stdout; both result files are saved regardless of this setting:

```powershell
.\bili-img.cmd upload .\one.jpg .\two.png --format json
```

Pass a folder to upload every supported image directly inside it:

```powershell
.\bili-img.cmd upload "C:\pictures\for-post" --format json
```

Folder scanning accepts `.jpg`, `.jpeg`, `.png`, `.gif`, and `.webp`
case-insensitively. Unsupported files and nested folders are ignored. Inputs are
sorted deterministically and deduplicated, so a file passed both directly and
through a folder is uploaded only once. A corrupt supported image is placed in
the failure list while other valid images continue.

Every valid upload run creates a uniquely named pair under
`%LOCALAPPDATA%\BilibiliImageUploader\outputs`:

- `bili-img-<run-id>.json` contains the full results report.
- `bili-img-<run-id>-urls.txt` contains only uploaded URLs, one per line, with
  no quotes, brackets, or other text.

Choose another location with `--output-dir`:

```powershell
.\bili-img.cmd upload "C:\pictures\for-post" --format json --output-dir "C:\upload results"
```

The tool checks that the output location is writable before contacting
Bilibili. It reports both saved paths on stderr. With `--format json`, stdout is
empty because the structured result is saved to the JSON file. The URL and
Markdown terminal formats remain available for pipelines in addition to the two
saved files.

The saved JSON contains `urls`, `failed`, `results`, and `summary` fields:

```json
{
  "urls": ["https://example.invalid/image.png"],
  "failed": [],
  "results": [
    {
      "path": "C:\\pictures\\image.png",
      "stage": "upload",
      "status": "uploaded",
      "attempts": 1,
      "url": "https://example.invalid/image.png",
      "publicly_verified": true
    }
  ],
  "summary": {"discovered": 1, "uploaded": 1, "failed": 0}
}
```

Transient failures are retried twice by default, for at most three upload
attempts per image. Change or disable retries with:

```powershell
.\bili-img.cmd upload "C:\pictures" --retries 4 --retry-delay 1
.\bili-img.cmd upload "C:\pictures" --retries 0
```

The delay uses exponential backoff and is capped at 30 seconds. Authentication,
local validation, malformed responses, unsafe returned URLs, and permanent API
rejections are not retried. An authentication rejection stops further requests
and records the remaining images as `not_attempted`.

> [!CAUTION]
> A timeout, connection loss, or server error can happen after Bilibili has
> already stored an image. Retrying such an ambiguous request may create a
> duplicate remote object. Use `--retries 0` when avoiding that risk matters
> more than automatic recovery.

The default 20 MiB limit is a local safety policy, not a claimed Bilibili limit:

```powershell
.\bili-img.cmd upload .\large.png --max-size-mb 30
```

By default, the tool retrieves part of the returned image with no authentication
and `Referer: https://example.com/` to detect obvious hotlink blocking. For a
more representative check, supply your blog's public origin:

```powershell
.\bili-img.cmd upload .\cover.jpg --public-referer https://your-blog.example/
```

Use `--skip-public-check` only when you intentionally do not want that second
request. If upload succeeds but verification fails, the URL is still saved (and
printed for URL/Markdown terminal formats), and the command exits with code 9.

## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | Success |
| 2 | Invalid command usage |
| 3 | Credentials missing or credential store unavailable |
| 4 | Authentication, CSRF, or account rejection |
| 5 | Local file validation or read failure |
| 6 | Network, TLS, timeout, or HTTP transport failure |
| 7 | Bilibili API error or malformed response |
| 8 | Batch has at least one successful URL and at least one failure |
| 9 | Upload succeeded, but public URL verification failed |
| 10 | Output directory or result-file write failure |

## Development and tests

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -Dev
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy
.\.venv\Scripts\python.exe -m pytest --cov --cov-report=term-missing
.\.venv\Scripts\python.exe -m build
```

Tests use generated temporary images and mocked HTTP transports. The normal test
suite does not contact Bilibili or modify external state.

## License

Licensed under the [Apache License 2.0](LICENSE).

## Attribution

The request fields were researched from
[`66CF/mcp-bilibili-img-uploader`](https://github.com/66CF/mcp-bilibili-img-uploader)
and independently implemented here. See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
