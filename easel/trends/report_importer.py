"""Zero-dependency stdlib Creator Center CSV / TSV / XLSX parser with Zip-Bomb & XXE protection."""
from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timedelta, timezone

from .desk import DeskError

SHANGHAI = timezone(timedelta(hours=8))
EXCEL_EPOCH = datetime(1899, 12, 30, tzinfo=SHANGHAI)

MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_ZIP_ENTRIES = 64
MAX_UNCOMPRESSED_XML_BYTES = 24 * 1024 * 1024
MAX_IMPORT_ROWS = 10_000

DTD_ENTITY_RE = re.compile(br"<!\s*(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
CELL_COORD_RE = re.compile(r"^([A-Z]+)(\d+)$")
WHITESPACE_RE = re.compile(r"\s+")
TITLE_NORM_RE = re.compile(r"[^\w\u4e00-\u9fff]+")

EMPTY_TOKENS = frozenset({"", "-", "--", "—", "——", "暂无", "暂无数据", "无", "null", "none", "n/a", "nan", "/"})

HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "content_id": ("作品id", "笔记id", "视频id", "动态id", "内容id", "itemid", "noteid", "objectid", "id"),
    "title": ("作品名称", "作品标题", "笔记标题", "视频描述", "内容标题", "作品描述", "描述", "标题", "文案", "动态内容"),
    "published_at": ("发布时间", "发表时间", "创建时间", "上线时间", "发布日期", "日期时间"),
    "content_type": ("作品类型", "笔记类型", "内容类型", "体裁", "内容形态", "类型", "形态"),
    "public_url": ("作品链接", "笔记链接", "原文链接", "视频链接", "分享链接", "链接", "url"),
    "impressions": ("曝光量", "曝光数", "曝光次数", "封面曝光", "展现量", "曝光"),
    "views": ("播放量", "观看量", "阅读量", "浏览量", "点击量", "播放数", "观看数", "播放", "观看", "阅读"),
    "likes": ("点赞量", "点赞数", "喜欢数", "获赞数", "点赞"),
    "comments": ("评论量", "评论数", "留言数", "评论"),
    "collects": ("收藏量", "收藏数", "收藏"),
    "shares": ("分享量", "分享数", "转发量", "转发数", "转发", "分享"),
    "recommends": ("推荐数", "推荐量", "红心推荐", "红心数", "朋友推荐", "推荐"),
    "followers_gained": ("涨粉数", "涨粉量", "涨粉", "净增关注", "新增关注", "主页涨粉", "新增粉丝", "净增粉丝", "带粉数"),
    "completion_rate_pct": ("完播率", "整体完播率", "完整播放率"),
    "five_sec_rate_pct": ("5秒完播率", "5s完播率", "前5秒完播率", "五秒完播率"),
    "avg_watch_sec": ("平均播放时长", "人均观看时长", "平均观看时长", "平均停留时长", "平均浏览时长", "播放时长"),
    "ctr_pct": ("封面点击率", "点击率", "曝光点击率", "ctr"),
}


def normalize_header(raw: str) -> str:
    cleaned = raw.strip().lower().lstrip("\ufeff")
    cleaned = re.sub(r"[\s_\-（）()【】\[\]/%％:：·.]+", "", cleaned)
    return cleaned


def normalize_title_for_key(title: str) -> str:
    return TITLE_NORM_RE.sub("", (title or "").strip().lower())[:120]


def make_content_key(raw_id: str | None, published_iso: str, title: str) -> str:
    if raw_id and raw_id.strip() and raw_id.strip().lower() not in EMPTY_TOKENS:
        return raw_id.strip()[:120]
    try:
        dt_sh = datetime.fromisoformat(published_iso).astimezone(SHANGHAI)
        minute_key = dt_sh.strftime("%Y-%m-%d %H:%M")
    except Exception:
        minute_key = published_iso[:16]
    digest = hashlib.sha1(f"{minute_key}|{normalize_title_for_key(title)}".encode("utf-8")).hexdigest()[:20]
    return f"auto:{digest}"


def parse_number_token(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if math.isfinite(val) and abs(val) <= 1e15 else None
    text = str(raw).strip().replace(",", "").replace("，", "")
    if text.lower() in EMPTY_TOKENS:
        return None
    mult = 1.0
    if text.endswith(("亿",)):
        mult = 1e8
        text = text[:-1].strip()
    elif text.lower().endswith(("万", "w")):
        mult = 1e4
        text = text[:-1].strip()
    elif text.lower().endswith("k"):
        mult = 1e3
        text = text[:-1].strip()
    text = re.sub(r"(?:次|人|篇|条|个)$", "", text).strip()
    try:
        val = float(text) * mult
    except ValueError:
        return None
    return val if math.isfinite(val) and abs(val) <= 1e15 else None


def parse_int_metric(raw: object) -> int | None:
    val = parse_number_token(raw)
    if val is None:
        return None
    return max(0, int(round(val)))


def parse_signed_int_metric(raw: object) -> int | None:
    val = parse_number_token(raw)
    if val is None:
        return None
    return int(round(val))


def parse_duration_seconds(raw: object) -> float | None:
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        fval = float(raw)
        return round(max(0.0, fval), 2) if math.isfinite(fval) and abs(fval) <= 1e9 else None
    text = str(raw).strip()
    if text.lower() in EMPTY_TOKENS:
        return None
    # mm:ss or hh:mm:ss
    if ":" in text:
        parts = text.split(":")
        try:
            nums = [float(p) for p in parts]
            if not all(math.isfinite(x) and 0 <= x <= 1e7 for x in nums):
                return None
            if len(nums) == 2:
                return round(nums[0] * 60 + nums[1], 2)
            if len(nums) == 3:
                return round(nums[0] * 3600 + nums[1] * 60 + nums[2], 2)
        except ValueError:
            return None
    m_min = re.match(r"^(?:(\d+(?:\.\d+)?)\s*分(?:钟)?)?\s*(\d+(?:\.\d+)?)?\s*(?:秒|s)?$", text, re.IGNORECASE)
    if m_min and (m_min.group(1) or m_min.group(2)):
        mins = float(m_min.group(1) or 0.0)
        secs = float(m_min.group(2) or 0.0)
        return round(mins * 60.0 + secs, 2)
    val = parse_number_token(text.rstrip("sS秒"))
    return round(max(0.0, val), 2) if val is not None else None


def parse_pct_cell(
    raw: object,
    *,
    is_excel_pct_styled: bool = False,
    header_has_pct_symbol: bool = False,
    column_is_ratio: bool = False,
) -> float | None:
    """Convert raw percentage cell into [0.0, 100.0] percentage scale without 100x distortion."""
    if raw is None:
        return None
    if isinstance(raw, str):
        s = raw.strip()
        if s.lower() in EMPTY_TOKENS:
            return None
        if s.endswith(("%", "％")):
            try:
                v = float(s[:-1].strip().replace(",", ""))
                return round(max(0.0, min(100.0, v)), 3)
            except ValueError:
                return None
    val = parse_number_token(raw)
    if val is None:
        return None
    if is_excel_pct_styled:
        val = val * 100.0
    elif not header_has_pct_symbol and column_is_ratio and 0.0 < val <= 1.0:
        val = val * 100.0
    return round(max(0.0, min(100.0, val)), 3)


def parse_published_datetime(raw: object) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        num = float(raw)
        if 30000.0 <= num <= 80000.0:
            dt = EXCEL_EPOCH + timedelta(days=num)
            return dt.isoformat(timespec="seconds")
    text = str(raw).strip()
    if text.lower() in EMPTY_TOKENS:
        return None
    # Numeric string representing Excel serial date
    try:
        num = float(text)
        if 30000.0 <= num <= 80000.0 and "-" not in text and "/" not in text:
            dt = EXCEL_EPOCH + timedelta(days=num)
            return dt.isoformat(timespec="seconds")
    except ValueError:
        pass

    normalized = (
        text.replace("年", "-")
        .replace("月", "-")
        .replace("日", " ")
        .replace("/", "-")
        .replace(".", "-")
    )
    normalized = WHITESPACE_RE.sub(" ", normalized).strip()
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=SHANGHAI)
        return dt.astimezone(SHANGHAI).isoformat(timespec="seconds")
    except ValueError:
        pass

    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%m-%d %H:%M"):
        try:
            parsed = datetime.strptime(normalized, fmt)
            if fmt == "%m-%d %H:%M":
                parsed = parsed.replace(year=datetime.now(SHANGHAI).year)
            return parsed.replace(tzinfo=SHANGHAI).isoformat(timespec="seconds")
        except ValueError:
            continue
    return None


def infer_content_type(raw: object, default_platform: str) -> str:
    if raw is not None:
        text = str(raw).strip().lower()
        if any(k in text for k in ("图文", "图片", "image", "note", "图集", "文章")) or text == "1":
            return "image_text"
        if any(k in text for k in ("视频", "video", "短视频", "竖版视频")) or text == "2":
            return "video"
    return "image_text" if default_platform == "xiaohongshu" else "video"


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _read_zip_xml_safe(zf: zipfile.ZipFile, member_name: str, budget: list[int]) -> ET.Element:
    try:
        info = zf.getinfo(member_name)
    except KeyError as err:
        raise DeskError(f"Excel 文件缺少必要结构 {member_name}", 400) from err
    chunks: list[bytes] = []
    with zf.open(info) as fp:
        while True:
            chunk = fp.read(65536)
            if not chunk:
                break
            budget[0] -= len(chunk)
            if budget[0] < 0:
                raise DeskError("Excel 解压后内容超出 24MB 安全上限，请拆分后导入", 413)
            chunks.append(chunk)
    raw = b"".join(chunks)
    # Strip null bytes to catch UTF-16 encoded <!DOCTYPE / <!ENTITY payloads
    if DTD_ENTITY_RE.search(raw.replace(b"\x00", b"")):
        raise DeskError("拒绝包含外部实体声明的 XML 文件", 400)
    try:
        return ET.fromstring(raw)
    except ET.ParseError as err:
        raise DeskError("Excel 文件 XML 格式损坏，无法解析", 400) from err


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _extract_si_text(si_elem: ET.Element) -> str:
    """Extract text from <si> while skipping <rPh> phonetic pronunciation runs."""
    parts: list[str] = []
    for child in si_elem:
        ctag = _local_tag(child.tag)
        if ctag == "t":
            parts.append(child.text or "")
        elif ctag == "r":
            for sub in child:
                if _local_tag(sub.tag) == "t":
                    parts.append(sub.text or "")
    return "".join(parts)


def parse_xlsx_grid(raw_bytes: bytes) -> list[list[tuple[object, bool]]]:
    """Return 2D grid of (cell_value, is_pct_styled) tuples from first worksheet of an .xlsx file."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes))
    except zipfile.BadZipFile as err:
        raise DeskError("无法识别的 .xlsx 文件格式", 400) from err

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise DeskError("Excel 内部文件条目过多，请导出标准单表文件", 400)
        names = set(zf.namelist())
        budget = [MAX_UNCOMPRESSED_XML_BYTES]

        # 1. Detect percentage cellXfs style indexes from xl/styles.xml
        pct_xf_indexes: set[int] = set()
        if "xl/styles.xml" in names:
            styles_root = _read_zip_xml_safe(zf, "xl/styles.xml", budget)
            custom_pct_fmt_ids: set[int] = {9, 10}
            for elem in styles_root.iter():
                if _local_tag(elem.tag) == "numFmt":
                    fmt_code = elem.attrib.get("formatCode", "")
                    if "%" in fmt_code:
                        try:
                            custom_pct_fmt_ids.add(int(elem.attrib["numFmtId"]))
                        except (KeyError, ValueError):
                            pass
            for elem in styles_root.iter():
                if _local_tag(elem.tag) == "cellXfs":
                    for xf_idx, xf in enumerate(elem):
                        if _local_tag(xf.tag) != "xf":
                            continue
                        try:
                            num_fmt_id = int(xf.attrib.get("numFmtId", "0"))
                        except ValueError:
                            num_fmt_id = 0
                        if num_fmt_id in custom_pct_fmt_ids:
                            pct_xf_indexes.add(xf_idx)

        # 2. Load sharedStrings.xml if present
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_root = _read_zip_xml_safe(zf, "xl/sharedStrings.xml", budget)
            for child in ss_root:
                if _local_tag(child.tag) == "si":
                    shared_strings.append(_extract_si_text(child))

        # 3. Resolve first worksheet path via workbook.xml + workbook.xml.rels
        sheet_path = "xl/worksheets/sheet1.xml"
        if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
            wb_root = _read_zip_xml_safe(zf, "xl/workbook.xml", budget)
            rels_root = _read_zip_xml_safe(zf, "xl/_rels/workbook.xml.rels", budget)
            rel_targets = {
                rel.attrib.get("Id", ""): rel.attrib.get("Target", "")
                for rel in rels_root
                if _local_tag(rel.tag) == "Relationship"
            }
            for elem in wb_root.iter():
                if _local_tag(elem.tag) == "sheet":
                    rid = next((v for k, v in elem.attrib.items() if k.endswith("id") and k != "sheetId"), "")
                    target = rel_targets.get(rid, "").lstrip("/")
                    if target:
                        cand = target if target.startswith("xl/") else f"xl/{target}"
                        if cand in names:
                            sheet_path = cand
                            break
        if sheet_path not in names:
            ws_candidates = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
            if not ws_candidates:
                raise DeskError("Excel 文件中未找到工作表数据", 400)
            sheet_path = ws_candidates[0]

        ws_root = _read_zip_xml_safe(zf, sheet_path, budget)
        grid: list[list[tuple[object, bool]]] = []

        for elem in ws_root.iter():
            if _local_tag(elem.tag) != "row":
                continue
            row_cells: dict[int, tuple[object, bool]] = {}
            next_col = 0
            for cell in elem:
                if _local_tag(cell.tag) != "c":
                    continue
                coord = cell.attrib.get("r", "")
                m_coord = CELL_COORD_RE.match(coord)
                col_idx = _col_letters_to_index(m_coord.group(1)) if m_coord else next_col
                next_col = col_idx + 1

                cell_type = cell.attrib.get("t", "")
                try:
                    style_idx = int(cell.attrib.get("s", "-1"))
                except ValueError:
                    style_idx = -1
                is_pct = style_idx in pct_xf_indexes

                val: object = None
                if cell_type == "inlineStr":
                    for sub in cell:
                        if _local_tag(sub.tag) == "is":
                            val = _extract_si_text(sub)
                            break
                else:
                    v_text = None
                    for sub in cell:
                        if _local_tag(sub.tag) == "v":
                            v_text = sub.text
                            break
                    if v_text is not None:
                        if cell_type == "s":
                            try:
                                s_idx = int(v_text)
                                val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                            except ValueError:
                                val = v_text
                            is_pct = False
                        elif cell_type in ("str", "e"):
                            val = v_text
                            is_pct = False
                        elif cell_type == "b":
                            val = "1" if v_text == "1" else "0"
                            is_pct = False
                        else:
                            try:
                                val = float(v_text)
                            except ValueError:
                                val = v_text
                row_cells[col_idx] = (val, is_pct)

            if row_cells:
                max_col = min(128, max(row_cells))
                grid.append([row_cells.get(c, ("", False)) for c in range(max_col + 1)])
                if len(grid) > MAX_IMPORT_ROWS + 20:
                    raise DeskError(f"单次最多导入 {MAX_IMPORT_ROWS} 行作品数据", 400)
        return grid


def parse_csv_grid(raw_bytes: bytes) -> list[list[tuple[object, bool]]]:
    decoded: str | None = None
    for enc in ("utf-8-sig", "utf-16", "gb18030"):
        try:
            decoded = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise DeskError("文件编码无法识别，请另存为 UTF-8 CSV 或标准 .xlsx 文件", 400)

    decoded = decoded.replace("\x00", "")
    sample = "\n".join(decoded.splitlines()[:10])
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(decoded), delimiter=delimiter)
    grid: list[list[tuple[object, bool]]] = []
    try:
        for row in reader:
            if not any(cell.strip() for cell in row):
                continue
            grid.append([(cell.strip(), False) for cell in row[:128]])
            if len(grid) > MAX_IMPORT_ROWS + 20:
                raise DeskError(f"单次最多导入 {MAX_IMPORT_ROWS} 行作品数据", 400)
    except csv.Error as err:
        raise DeskError("CSV 报表存在畸形引号或超长单元格，请在表格软件中另存为标准 UTF-8 CSV 或 .xlsx 后重试", 400) from err
    return grid


def _match_header_row(grid: list[list[tuple[object, bool]]]) -> tuple[int, dict[str, int], dict[str, str]]:
    """Locate header row (within first 15 rows, since platform exports often prepend 1-4 summary rows)."""
    alias_lookup: dict[str, str] = {}
    for canonical, syns in HEADER_ALIASES.items():
        for syn in syns:
            alias_lookup[normalize_header(syn)] = canonical

    best_row_idx = -1
    best_map: dict[str, int] = {}
    best_raw_headers: dict[str, str] = {}

    for r_idx, row in enumerate(grid[:15]):
        col_map: dict[str, int] = {}
        raw_hdrs: dict[str, str] = {}
        for c_idx, (val, _) in enumerate(row):
            raw_str = str(val or "").strip()
            if not raw_str:
                continue
            norm = normalize_header(raw_str)
            matched_field = alias_lookup.get(norm)
            if not matched_field:
                # Substring match for headers like "播放量(次)" or "完播率(%)"
                for syn_norm, canonical in alias_lookup.items():
                    if len(syn_norm) >= 2 and syn_norm in norm:
                        # Avoid matching "5秒完播率" as generic "完播率"
                        if canonical == "completion_rate_pct" and ("5秒" in norm or "5s" in norm):
                            matched_field = "five_sec_rate_pct"
                        else:
                            matched_field = canonical
                        break
            if matched_field and matched_field not in col_map:
                col_map[matched_field] = c_idx
                raw_hdrs[matched_field] = raw_str
        if len(col_map) > len(best_map) and ("views" in col_map or "title" in col_map):
            best_row_idx = r_idx
            best_map = col_map
            best_raw_headers = raw_hdrs

    if best_row_idx < 0 or ("title" not in best_map and "content_id" not in best_map):
        raise DeskError("未识别到有效的作品表头（需至少包含「作品标题/描述」及「发布时间/播放量」等列）", 400)
    return best_row_idx, best_map, best_raw_headers


def parse_creator_report_bytes(
    raw_bytes: bytes,
    *,
    filename: str,
    platform: str,
) -> dict:
    """Parse Creator Center .csv / .tsv / .xlsx export into normalized work dicts."""
    if not raw_bytes:
        raise DeskError("上传文件内容为空", 400)
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise DeskError("上传文件不能超过 8MB", 413)

    if raw_bytes[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or (
        filename.lower().endswith(".xls") and raw_bytes[:4] != b"PK\x03\x04"
    ):
        raise DeskError("暂不支持旧版二进制 .xls 格式，请在 Excel 或 WPS 中另存为 .xlsx 或 .csv 后上传", 400)

    is_xlsx = filename.lower().endswith(".xlsx") or raw_bytes[:4] == b"PK\x03\x04"
    grid = parse_xlsx_grid(raw_bytes) if is_xlsx else parse_csv_grid(raw_bytes)
    if len(grid) < 2:
        raise DeskError("报表中没有可导入的作品数据行", 400)

    hdr_idx, col_map, raw_headers = _match_header_row(grid)
    data_rows = grid[hdr_idx + 1:]

    # Pre-scan percentage columns without '%' in header to detect whether pure float column is ratio (0..1)
    ratio_cols: dict[str, bool] = {}
    for pct_field in ("completion_rate_pct", "five_sec_rate_pct", "ctr_pct"):
        c_idx = col_map.get(pct_field)
        if c_idx is None:
            continue
        hdr_raw = raw_headers.get(pct_field, "")
        if "%" in hdr_raw or "％" in hdr_raw:
            ratio_cols[pct_field] = False
            continue
        numeric_vals: list[float] = []
        saw_pct_char = False
        for row in data_rows:
            if c_idx >= len(row):
                continue
            val, is_styled = row[c_idx]
            if is_styled:
                continue
            if isinstance(val, str) and ("%" in val or "％" in val):
                saw_pct_char = True
                break
            num = parse_number_token(val)
            if num is not None and num > 0:
                numeric_vals.append(num)
        ratio_cols[pct_field] = (not saw_pct_char) and bool(numeric_vals) and max(numeric_vals) <= 1.0

    items_by_key: dict[str, dict] = {}
    skipped = 0
    now_iso = datetime.now(SHANGHAI).isoformat(timespec="seconds")

    def cell_at(row: list[tuple[object, bool]], field: str) -> tuple[object, bool]:
        idx = col_map.get(field)
        if idx is None or idx >= len(row):
            return None, False
        return row[idx]

    for row in data_rows:
        raw_title, _ = cell_at(row, "title")
        raw_cid, _ = cell_at(row, "content_id")
        title_str = WHITESPACE_RE.sub(" ", str(raw_title or "").strip())
        cid_str = str(raw_cid or "").strip()

        if (not title_str or title_str.lower() in EMPTY_TOKENS) and (not cid_str or cid_str.lower() in EMPTY_TOKENS):
            skipped += 1
            continue
        # Skip summary/total footer rows often appended by platform exports
        if title_str in ("合计", "总计", "汇总", "平均值", "均值", "Total", "Summary"):
            skipped += 1
            continue

        raw_pub, _ = cell_at(row, "published_at")
        parsed_pub = parse_published_datetime(raw_pub)
        pub_iso = parsed_pub or now_iso
        final_title = (title_str if title_str and title_str.lower() not in EMPTY_TOKENS else f"作品 {cid_str}")[:300]
        content_key = make_content_key(cid_str, pub_iso, final_title)

        raw_ctype, _ = cell_at(row, "content_type")
        ctype = infer_content_type(raw_ctype, platform)

        raw_url, _ = cell_at(row, "public_url")
        url_str = str(raw_url or "").strip()
        public_url = url_str[:1200] if url_str.startswith(("http://", "https://")) else None

        views = parse_int_metric(cell_at(row, "views")[0])
        impressions = parse_int_metric(cell_at(row, "impressions")[0])
        likes = parse_int_metric(cell_at(row, "likes")[0])
        comments = parse_int_metric(cell_at(row, "comments")[0])
        collects = parse_int_metric(cell_at(row, "collects")[0])
        shares = parse_int_metric(cell_at(row, "shares")[0])
        recommends = parse_int_metric(cell_at(row, "recommends")[0]) if platform == "wechat_channels" else None
        followers_gained = parse_signed_int_metric(cell_at(row, "followers_gained")[0])
        avg_watch_sec = parse_duration_seconds(cell_at(row, "avg_watch_sec")[0])

        comp_val, comp_styled = cell_at(row, "completion_rate_pct")
        completion_rate_pct = (
            parse_pct_cell(
                comp_val,
                is_excel_pct_styled=comp_styled,
                header_has_pct_symbol=("%" in raw_headers.get("completion_rate_pct", "")),
                column_is_ratio=ratio_cols.get("completion_rate_pct", False),
            )
            if ctype == "video" else None
        )

        five_val, five_styled = cell_at(row, "five_sec_rate_pct")
        five_sec_rate_pct = (
            parse_pct_cell(
                five_val,
                is_excel_pct_styled=five_styled,
                header_has_pct_symbol=("%" in raw_headers.get("five_sec_rate_pct", "")),
                column_is_ratio=ratio_cols.get("five_sec_rate_pct", False),
            )
            if ctype == "video" else None
        )

        ctr_val, ctr_styled = cell_at(row, "ctr_pct")
        ctr_pct = parse_pct_cell(
            ctr_val,
            is_excel_pct_styled=ctr_styled,
            header_has_pct_symbol=("%" in raw_headers.get("ctr_pct", "")),
            column_is_ratio=ratio_cols.get("ctr_pct", False),
        )
        # Preserve actual field availability before legacy dashboard defaults and derived CTR.
        available = {
            "published_at": parsed_pub, "impressions": impressions, "views": views,
            "likes": likes, "comments": comments, "shares": shares, "collects": collects,
            "recommends": recommends, "followers_gained": followers_gained,
            "completion_rate_pct": completion_rate_pct, "five_sec_rate_pct": five_sec_rate_pct,
            "avg_watch_sec": avg_watch_sec, "ctr_pct": ctr_pct,
        }
        if ctr_pct is None and impressions and impressions > 0 and views and platform in ("xiaohongshu", "kuaishou"):
            ctr_pct = round(min(100.0, (views / impressions) * 100.0), 2)

        items_by_key[content_key] = {
            "content_key": content_key,
            "available_fields": [k for k, value in available.items() if value is not None],
            "content_type": ctype,
            "title": final_title,
            "published_at": pub_iso,
            "public_url": public_url,
            "impressions": impressions,
            "views": views or 0,
            "likes": likes or 0,
            "comments": comments or 0,
            "collects": collects or 0,
            "shares": shares or 0,
            "recommends": recommends,
            "followers_gained": followers_gained or 0,
            "completion_rate_pct": completion_rate_pct,
            "five_sec_rate_pct": five_sec_rate_pct,
            "avg_watch_sec": avg_watch_sec,
            "ctr_pct": ctr_pct,
        }

    if not items_by_key:
        raise DeskError("未解析出任何有效的作品记录，请检查文件是否为空表", 400)

    return {
        "items": list(items_by_key.values()),
        "matched_columns": sorted(col_map.keys()),
        "skipped_rows": skipped,
    }
