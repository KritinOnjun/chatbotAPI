import os
import sys

from utils import process_image_bytes

UPLOAD_DIR = "./data/uploads"
RESIZABLE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
# Only overwrite if reprocessing actually helps by a meaningful margin. This
# is what makes re-running this script safe: an already-shrunk file
# re-encodes to about the same size (or slightly larger -- JPEG re-compression
# doesn't shrink further) and falls under this threshold, so it's left alone
# instead of losing quality to another lossy re-save.
MIN_SAVINGS_RATIO = 0.10


def migrate_uploads(upload_dir: str = UPLOAD_DIR, dry_run: bool = False) -> dict:
    """
    One-off cleanup for images that were uploaded before api.py started
    resizing/compressing them on the way in (see utils.process_image_bytes).
    Walks upload_dir and overwrites each PNG/JPEG/WEBP IN PLACE at its
    existing filename -- critical, since data/config.json references these
    files by exact URL. GIFs are skipped entirely, matching admin_upload's
    behavior of leaving GIF uploads untouched.
    """
    results = []
    total_before = 0
    total_after = 0

    for filename in sorted(os.listdir(upload_dir)):
        ext = os.path.splitext(filename)[1].lower()
        if ext not in RESIZABLE_EXTS:
            continue
        path = os.path.join(upload_dir, filename)
        with open(path, "rb") as f:
            original = f.read()

        try:
            processed = process_image_bytes(original, ".jpg" if ext == ".jpeg" else ext)
        except Exception as e:
            results.append({"file": filename, "status": "error", "detail": str(e)})
            continue

        before, after = len(original), len(processed)
        total_before += before

        if after < before * (1 - MIN_SAVINGS_RATIO):
            total_after += after
            if not dry_run:
                with open(path, "wb") as f:
                    f.write(processed)
            results.append({"file": filename, "status": "updated", "before": before, "after": after})
        else:
            total_after += before
            results.append({"file": filename, "status": "skipped (already optimized)", "before": before, "after": after})

    return {
        "total_files": len(results),
        "updated": sum(1 for r in results if r["status"] == "updated"),
        "skipped": sum(1 for r in results if r["status"].startswith("skipped")),
        "errors": sum(1 for r in results if r["status"] == "error"),
        "total_bytes_before": total_before,
        "total_bytes_after": total_after,
        "files": results,
    }


if __name__ == "__main__":
    dry = "--dry-run" in sys.argv
    result = migrate_uploads(dry_run=dry)
    print(
        f"{'[DRY RUN] ' if dry else ''}Processed {result['total_files']} files "
        f"({result['updated']} updated, {result['skipped']} skipped, {result['errors']} errors)"
    )
    print(f"Total size: {result['total_bytes_before'] / 1e6:.1f}MB -> {result['total_bytes_after'] / 1e6:.1f}MB")
    for r in result["files"]:
        if r["status"] == "updated":
            print(f"  {r['file']}: {r['before'] / 1e6:.2f}MB -> {r['after'] / 1e6:.2f}MB")
