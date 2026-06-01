# mysql-blob-optimize

Shrink images stored in a **MySQL BLOB column**. It walks a table row by row, reads each image, resizes it with Pillow to a maximum dimension (preserving aspect ratio) and/or re-encodes it, then writes the smaller image back. Built for tables full of ID-card style photos (visitors, badges, members) that have bloated over time.

## ⚠️ Safety first

- **Dry-run by default.** Without `--apply` it writes nothing — it only reports how much space you would save.
- **Back up the table before applying:**
  ```bash
  mysqldump -u USER -p DB TABLE > TABLE.backup.sql
  ```
- Test on a copy first, or use `--limit 20` for a small trial run.

## Install

```bash
pip install -r requirements.txt
```

## Usage

```bash
# 1) Dry-run: see the savings, change nothing
python blobshrink.py --host 10.0.0.5 --user app --database visitors \
    --table visitor --column photo --pk visitor_id --max-dim 64 -v

# 2) Apply for real (after backup)
python blobshrink.py --config db.json --table visitor --column photo --apply

# 3) Compress only (no resize), force JPEG quality 80
python blobshrink.py --config db.json --table visitor --column photo \
    --mode compress --format JPEG --quality 80 --apply
```

### Config file

Put stable connection/target options in a JSON file (CLI flags override it). See [`config.example.json`](config.example.json). **Never** store the password there — use `MYSQL_PWD` or the interactive prompt.

```bash
export MYSQL_PWD='...'        # or omit and you'll be prompted
python blobshrink.py --config db.json --apply
```

## Options

| Flag | Default | Description |
|------|---------|-------------|
| `--host` / `--port` | `127.0.0.1` / `3306` | MySQL server |
| `--user` / `--database` | — | Credentials / schema (required) |
| `--password` | — | Else `MYSQL_PWD` env var, else prompt |
| `--table` / `--column` | — | Table and BLOB column (required) |
| `--pk` | `id` | Primary-key column used to locate rows |
| `--where` | — | Extra raw SQL filter (advanced) |
| `--max-dim` | `64` | Longest side in px for `--mode fit` |
| `--mode` | `fit` | `fit` = resize + re-encode, `compress` = re-encode only |
| `--format` | `keep` | `keep` / `JPEG` / `PNG` / `WEBP` |
| `--quality` | `85` | JPEG/WebP quality |
| `--no-exif` | off | Skip EXIF auto-rotation |
| `--batch` | `200` | Rows read per page (keyset pagination) |
| `--limit` | `0` | Process at most N rows (0 = all) |
| `--force` | off | Write even if the result isn't smaller |
| `--apply` | off | **Actually write** (otherwise dry-run) |
| `-v, --verbose` | off | Per-row output |

## How it works

- Reads rows with **keyset pagination** (`WHERE pk > last ORDER BY pk LIMIT batch`) so it scales to large tables without huge `OFFSET`s.
- Identifiers (table/column/pk) are validated against `^[A-Za-z0-9_]+$` and backtick-quoted; all values are passed as bound parameters.
- A row is only overwritten when the new image is smaller (unless `--force`).
- EXIF rotation is baked into the pixels before resize; the EXIF block is then dropped, saving extra bytes.

## Testing

```bash
python -m pytest
```

The tests cover the image pipeline and identifier validation — no database required.

## License

MIT — see [LICENSE](LICENSE).
