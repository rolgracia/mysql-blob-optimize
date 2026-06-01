#!/usr/bin/env python3
"""blobshrink - Normalize/optimize images stored in a MySQL BLOB column.

Walks a table row by row, reads each image from a BLOB column, resizes it with
Pillow to a maximum dimension (preserving aspect ratio) and/or re-encodes it,
then writes the smaller image back. Designed to shrink tables full of ID-card
style photos.

SAFETY: runs in dry-run mode by default (reports savings, writes nothing).
Pass --apply to modify the table. ALWAYS back up the table first:
    mysqldump -u USER -p DB TABLE > TABLE.backup.sql

Everything is configurable: connection, table, column, primary key, target
size, mode, output format and quality. Options can come from the command line
or a JSON config file (--config); CLI values win.

Usage:
    # Dry-run (no writes): see how much you would save
    python blobshrink.py --host 10.0.0.5 --user app --database visitors \
        --table visitor --column photo --pk visitor_id --max-dim 64

    # Apply it for real (after a backup!)
    python blobshrink.py --config db.json --table visitor --column photo --apply

    # Just compress, don't resize; force JPEG quality 80
    python blobshrink.py --config db.json --table visitor --column photo \
        --mode compress --format JPEG --quality 80 --apply
"""
import argparse
import getpass
import json
import os
import re
import sys
from io import BytesIO

try:
    import mysql.connector
except ImportError:
    print("error: missing dependency. Run: pip install mysql-connector-python",
          file=sys.stderr)
    sys.exit(1)

try:
    from PIL import Image, ImageOps
except ImportError:
    print("error: missing dependency. Run: pip install Pillow", file=sys.stderr)
    sys.exit(1)

IDENT_RE = re.compile(r"^[A-Za-z0-9_]+$")


def qident(name):
    """Validate and backtick-quote a SQL identifier (table/column name)."""
    if not name or not IDENT_RE.match(name):
        raise ValueError(f"invalid SQL identifier: {name!r} "
                         "(use only letters, digits and underscore)")
    return f"`{name}`"


def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def optimize_image(blob, *, max_dim, mode, out_format, quality, fix_orientation):
    """Return (new_bytes, src_format, out_format) for an image BLOB.

    mode='fit'      -> resize so the longest side <= max_dim (ratio preserved)
    mode='compress' -> keep size, only re-encode
    out_format='keep' keeps the original format; otherwise force JPEG/PNG/WEBP.
    """
    im = Image.open(BytesIO(blob))
    im.load()
    src_format = im.format or "JPEG"

    if fix_orientation:
        # Bake EXIF rotation into pixels; saving below drops the EXIF block.
        im = ImageOps.exif_transpose(im)

    if mode == "fit":
        im.thumbnail((max_dim, max_dim), Image.LANCZOS)

    target = src_format if out_format == "keep" else out_format
    target = target.upper()
    if target == "JPG":
        target = "JPEG"

    if target == "JPEG" and im.mode not in ("RGB", "L"):
        im = im.convert("RGB")

    save_kwargs = {}
    if target == "JPEG":
        save_kwargs = {"quality": quality, "optimize": True, "progressive": True}
    elif target == "PNG":
        save_kwargs = {"optimize": True}
    elif target == "WEBP":
        save_kwargs = {"quality": quality, "method": 6}

    buf = BytesIO()
    im.save(buf, format=target, **save_kwargs)
    return buf.getvalue(), src_format, target


def fetch_page(cursor, table, pk, col, where, last_pk, batch):
    """Keyset-paginated read: rows with pk > last_pk, ordered by pk."""
    if last_pk is None:
        clause = f" WHERE ({where})" if where else ""
        sql = f"SELECT {pk}, {col} FROM {table}{clause} ORDER BY {pk} ASC LIMIT %s"
        cursor.execute(sql, (batch,))
    else:
        clause = f" AND ({where})" if where else ""
        sql = (f"SELECT {pk}, {col} FROM {table} WHERE {pk} > %s{clause} "
               f"ORDER BY {pk} ASC LIMIT %s")
        cursor.execute(sql, (last_pk, batch))
    return cursor.fetchall()


def run(args):
    table = qident(args.table)
    pk = qident(args.pk)
    col = qident(args.column)

    conn = mysql.connector.connect(
        host=args.host, port=args.port, user=args.user,
        password=args.password, database=args.database,
    )
    read_cur = conn.cursor(buffered=True)
    write_cur = conn.cursor()

    stats = dict(seen=0, processed=0, updated=0, skipped=0, errors=0,
                 before=0, after=0)
    last_pk = None
    mode_label = "APPLY" if args.apply else "DRY-RUN"
    print(f"[{mode_label}] {args.database}.{args.table}.{args.column} "
          f"mode={args.mode} max_dim={args.max_dim} format={args.format} "
          f"quality={args.quality}")

    try:
        while True:
            rows = fetch_page(read_cur, table, pk, col, args.where, last_pk, args.batch)
            if not rows:
                break
            last_pk = rows[-1][0]
            updates = []

            for pk_val, blob in rows:
                stats["seen"] += 1
                if args.limit and stats["processed"] >= args.limit:
                    break
                if blob is None or len(blob) == 0:
                    stats["skipped"] += 1
                    continue
                stats["processed"] += 1
                old_size = len(blob)
                stats["before"] += old_size

                try:
                    new_blob, src_fmt, out_fmt = optimize_image(
                        bytes(blob),
                        max_dim=args.max_dim, mode=args.mode,
                        out_format=args.format, quality=args.quality,
                        fix_orientation=not args.no_exif,
                    )
                except Exception as exc:  # noqa: BLE001 - report and keep going
                    stats["errors"] += 1
                    stats["after"] += old_size
                    if args.verbose:
                        print(f"  ! {args.pk}={pk_val}: skip ({exc})", file=sys.stderr)
                    continue

                new_size = len(new_blob)
                keep_new = (new_size < old_size) or args.force
                if keep_new:
                    stats["after"] += new_size
                    stats["updated"] += 1
                    if args.apply:
                        updates.append((new_blob, pk_val))
                    if args.verbose:
                        pct = (1 - new_size / old_size) * 100 if old_size else 0
                        print(f"  {args.pk}={pk_val}: {human(old_size)} -> "
                              f"{human(new_size)} ({pct:+.0f}%) {src_fmt}->{out_fmt}")
                else:
                    stats["after"] += old_size
                    stats["skipped"] += 1

            if args.apply and updates:
                write_cur.executemany(
                    f"UPDATE {table} SET {col}=%s WHERE {pk}=%s", updates)
                conn.commit()

            if args.limit and stats["processed"] >= args.limit:
                break
    finally:
        read_cur.close()
        write_cur.close()
        conn.close()

    saved = stats["before"] - stats["after"]
    pct = (saved / stats["before"] * 100) if stats["before"] else 0
    print("-" * 60)
    print(f"rows seen={stats['seen']} processed={stats['processed']} "
          f"updated={stats['updated']} skipped={stats['skipped']} "
          f"errors={stats['errors']}")
    print(f"size {human(stats['before'])} -> {human(stats['after'])} "
          f"(saved {human(saved)}, {pct:.1f}%)")
    if not args.apply and stats["updated"]:
        print("\nThis was a DRY-RUN. Re-run with --apply to write the changes "
              "(back up the table first).")
    return 0


def load_config(argv):
    """Pre-parse --config so its values become argparse defaults."""
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config")
    known, _ = pre.parse_known_args(argv)
    if not known.config:
        return {}
    with open(known.config, "r", encoding="utf-8") as f:
        return json.load(f)


def build_parser():
    p = argparse.ArgumentParser(
        description="Resize/optimize images in a MySQL BLOB column (dry-run by default).")
    # Connection
    p.add_argument("--config", help="JSON file with default options")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=3306)
    p.add_argument("--user")
    p.add_argument("--password", help="DB password (else env MYSQL_PWD or prompt)")
    p.add_argument("--database", "--db", dest="database")
    # Target
    p.add_argument("--table", help="Table name")
    p.add_argument("--column", help="BLOB column holding the image")
    p.add_argument("--pk", default="id", help="Primary-key column (default: id)")
    p.add_argument("--where", help="Extra SQL filter (advanced, raw SQL)")
    # Optimization
    p.add_argument("--max-dim", type=int, default=64,
                   help="Max width/height in px for mode=fit (default: 64)")
    p.add_argument("--mode", choices=["fit", "compress"], default="fit",
                   help="fit=resize+re-encode, compress=re-encode only")
    p.add_argument("--format", choices=["keep", "JPEG", "PNG", "WEBP"],
                   default="keep", help="Output format (default: keep original)")
    p.add_argument("--quality", type=int, default=85, help="JPEG/WebP quality")
    p.add_argument("--no-exif", action="store_true",
                   help="Do NOT auto-rotate via EXIF before resizing")
    # Behavior
    p.add_argument("--batch", type=int, default=200, help="Rows read per page")
    p.add_argument("--limit", type=int, default=0, help="Process at most N rows (0=all)")
    p.add_argument("--force", action="store_true",
                   help="Write even if the result is not smaller")
    p.add_argument("--apply", action="store_true",
                   help="Actually write changes (default: dry-run)")
    p.add_argument("--verbose", "-v", action="store_true", help="Per-row output")
    return p


def resolve_password(args):
    if args.password:
        return args.password
    if os.environ.get("MYSQL_PWD"):
        return os.environ["MYSQL_PWD"]
    return getpass.getpass(f"MySQL password for {args.user}@{args.host}: ")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    config = load_config(argv)
    parser = build_parser()
    parser.set_defaults(**config)
    args = parser.parse_args(argv)

    missing = [n for n in ("user", "database", "table", "column")
               if not getattr(args, n)]
    if missing:
        parser.error("missing required option(s): " + ", ".join("--" + m for m in missing))

    try:
        args.table and qident(args.table)
        qident(args.column)
        qident(args.pk)
    except ValueError as exc:
        parser.error(str(exc))

    args.password = resolve_password(args)

    try:
        return run(args)
    except mysql.connector.Error as exc:
        print(f"database error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
