#!/usr/bin/env python3
"""Standardized evidence-driven IP Persona Pack ingestion & compliance filter CLI (zero third-party deps).

Usage:
  python3 scripts/ingest_persona_pack.py --input new_candidates.json --output pack_to_import.json
  python3 scripts/ingest_persona_pack.py --csv colleague_pgy_export.csv --mother-track 3B_three_highs_metabolic_diet --output pack.json

Enforces:
1. Real-data threshold gate: rejects ad notes (`isAdNote=1`), certified hospital/doctor accounts,
   one-off patient crisis vents, and accounts without benchmark evidence (`benchmark_refs`).
2. Strict compliance gate: blocks hard-sell insurance titles, uncertified clinical hospital/department terms,
   adverse-selection gray phrases, and forbidden environment labels.
3. Outputs standardized JSON payload ready for hot-import via `POST /api/v1/desk/persona-onboarding/admin/import-pack`.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from pathlib import Path

MED_CERT_RE = re.compile(r"(主任医师|副主任医师|主治医师|执业医师|三甲|医院.*科|心内科|肿瘤科|呼吸科|医学博士|卫健委|疾控|医保局|社保局)")
PATIENT_VENT_RE = re.compile(r"(肺癌晚期|癌前病变|确诊晚期|化疗第\d+次|在医院哭了一夜|真心求助.*90多岁)")
FORBIDDEN_AD_ADVERSE_RE = re.compile(
    r"(保险代理人|保险经纪人|保单整理师|理赔专家|买我这款|私信投保|加我微|微信号|斯你|100%赔|包赔|包治|"
    r"隐瞒病史|别用医保卡|熬过2年|体检前吃药|别留错关键信息)"
)


def clean_env(text: str) -> str:
    return (text or "").replace("内网", "平台运行环境").strip()


def validate_card_entry(card: dict) -> list[str]:
    errs: list[str] = []
    cid = str(card.get("id") or "").strip()
    if not re.fullmatch(r"[a-z0-9_]{4,64}", cid):
        errs.append(f"卡片 ID `{cid}` 需为 4-64 位小写字母/数字/下划线")
    refs = card.get("benchmark_refs") or []
    if not isinstance(refs, list) or not [r for r in refs if str(r).strip()]:
        errs.append(f"卡片 `{cid}` 缺少实证对标依据 `benchmark_refs`（严禁无数据凭空编卡）")
    if not str(card.get("mother_track_id") or "").strip():
        errs.append(f"卡片 `{cid}` 缺少 `mother_track_id`")
    blob = " ".join([
        str(card.get("style_tag") or ""),
        str(card.get("voice_tag") or ""),
        str(card.get("positioning") or ""),
        " ".join(card.get("nickname_templates") or []),
        " ".join(card.get("bio_lines") or []),
        json.dumps(card.get("hotspot_demos") or [], ensure_ascii=False),
    ])
    if "内网" in json.dumps(card, ensure_ascii=False):
        errs.append(f"卡片 `{cid}` 包含禁用环境标签")
    m = FORBIDDEN_AD_ADVERSE_RE.search(blob)
    if m:
        errs.append(f"卡片 `{cid}` 触碰硬广或逆选择合规红线词：`{m.group(0)}`")
    return errs


def convert_raw_rows_to_candidates(
    raw_rows: list[dict],
    mother_track_id: str,
    stem_label: str = "batch",
    min_reads: int = 2000,
) -> tuple[list[dict], dict]:
    stats = {
        "total": 0,
        "filtered_doctor_gov": 0,
        "filtered_patient_vent": 0,
        "filtered_hard_ad": 0,
        "filtered_low_metric": 0,
        "kept_benchmarks": 0,
        "rejected_count": 0,
    }
    benchmarks: list[dict] = []
    for row in raw_rows:
        stats["total"] += 1
        name = clean_env(str(row.get("name") or row.get("nickname") or row.get("author_name") or ""))
        bio = clean_env(str(row.get("bio") or row.get("personal_tags") or row.get("feature_tags") or ""))
        sample_title = clean_env(str(row.get("sample_title") or row.get("title") or ""))
        kw = clean_env(str(row.get("track") or row.get("keyword") or "实证民生科普"))
        if not name:
            stats["rejected_count"] += 1
            continue
        blob = f"{name} {bio} {sample_title} {kw}"
        if MED_CERT_RE.search(blob):
            stats["filtered_doctor_gov"] += 1
            stats["rejected_count"] += 1
            continue
        if PATIENT_VENT_RE.search(blob):
            stats["filtered_patient_vent"] += 1
            stats["rejected_count"] += 1
            continue
        if FORBIDDEN_AD_ADVERSE_RE.search(blob):
            stats["filtered_hard_ad"] += 1
            stats["rejected_count"] += 1
            continue
        read_mid = int(float(row.get("read_mid") or row.get("read_median") or row.get("reads") or 0))
        fans = int(float(row.get("fans_count") or row.get("fans") or row.get("author_fans") or 0))
        if read_mid < min_reads:
            stats["filtered_low_metric"] += 1
            stats["rejected_count"] += 1
            continue
        stats["kept_benchmarks"] += 1
        g_raw = str(row.get("gender") or "").lower()
        g_key = "male" if ("男" in g_raw or g_raw == "male") else "female"
        benchmarks.append({
            "name": name,
            "gender": g_key,
            "track": kw,
            "read_mid": read_mid,
            "fans": fans,
            "tags": bio,
        })

    cards: list[dict] = []
    for gender_key, g_cn in (("female", "女"), ("male", "男")):
        sub = [b for b in benchmarks if b["gender"] == gender_key]
        if not sub:
            continue
        sub.sort(key=lambda x: x["read_mid"], reverse=True)
        top_refs = [f"{b['name']}(粉{b['fans']}/阅{b['read_mid']})" for b in sub[:3]]
        slug = re.sub(r"[^a-z0-9_]", "_", f"ext_{mother_track_id.lower()}_{gender_key}_{stem_label.lower()}")[:56]
        role_noun = "清醒姐姐" if gender_key == "female" else "务实老哥"
        trk_label = sub[0]["track"]
        cards.append({
            "id": slug,
            "quadrant": "Q3_贴近疾病体检就医与照护",
            "sub_niche": trk_label,
            "mother_track_id": mother_track_id,
            "gender": gender_key,
            "age_band": "28-44",
            "life_stage": f"关注{trk_label}与家庭健康的{role_noun}",
            "style_tag": f"{trk_label[:6]}明白{('姐' if gender_key == 'female' else '哥')}",
            "voice_tag": "实证拆解 · 80%实用避坑+20%看诊留单常识",
            "requires_real_experience": False,
            "recommended_palette": "mist_teal" if gender_key == "female" else "cloud_indigo",
            "recommended_cover_layout": "matrix_compare",
            "default_life_stage_id": "sandwich_pillar_32_46",
            "default_career_lens_id": "data_engineer" if gender_key == "male" else "family_steward",
            "default_voice_skeleton_id": "硬核横评派",
            "positioning": f"长期研究{trk_label}实操与家庭健康成本的{role_noun}，结合日常热搜用一页对比卡拆解常见误区、复查归档与窗口报销少花冤枉钱门道",
            "nickname_templates": [f"{{名}}聊{trk_label[:4]}", f"{{名}}的避坑备忘", f"{{名}}健康明白账"],
            "bio_lines": [
                f"👋 关注{trk_label}与全家健康的买方观察员（{g_cn}视角）",
                "🔍 日常热搜去伪存真 · 低阻力习惯 · 省钱避坑",
                "📋 顺手整理年度体检归档与看诊留单实用一页卡",
                "❤️ 说人话讲实据，有用的卡片记得收藏",
            ],
            "hotspot_demos": [
                {"hotspot": f"{trk_label}高频误区热议", "demo_title": f"关于{trk_label[:6]}最容易做反的3件小事，1张表对清", "angle_note": "先给直观正误对比拿高收藏，尾页顺挂年度体检复查或门诊统筹留单提醒"},
                {"hotspot": "家庭换季看诊与健康支出盘点", "demo_title": "平时做好这3步记录，去窗口复查和报销少跑两趟冤枉路", "angle_note": "梳理日常指标记录、医保定点核对与单据归档夹"},
            ],
            "match_tags": [g_cn, trk_label, "一页对比表"],
            "anti_pitfalls": ["严禁代替专业医疗人员下临床诊断或开处方", "严禁硬广推销与违规导流"],
            "benchmark_refs": top_refs,
        })
    return cards, stats


def convert_csv_rows_to_candidates(csv_path: Path, mother_track_id: str, min_reads: int = 2000) -> tuple[list[dict], dict]:
    with csv_path.open(encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    return convert_raw_rows_to_candidates(rows, mother_track_id, stem_label=csv_path.stem, min_reads=min_reads)


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate or ingest external benchmark data into an Easel IP Persona Pack.")
    parser.add_argument("--input", type=Path, help="Candidate JSON pack OR raw scraped benchmark JSON array")
    parser.add_argument("--csv", type=Path, help="External benchmark CSV to filter and distill into candidate sample cards")
    parser.add_argument("--mother-track", default="2D_flex_work_retire_medicare", help="Target mother_track_id when distilling raw rows")
    parser.add_argument("--min-reads", type=int, default=2000, help="Minimum median/note reads required for raw benchmark filtering")
    parser.add_argument("--source-tag", default="external_batch_import", help="Provenance tag recorded in catalog")
    parser.add_argument("--output", type=Path, required=True, help="Output validated import pack JSON path")
    args = parser.parse_args()

    if not args.input and not args.csv:
        parser.error("Must specify either --input <json> or --csv <csv>")

    pack: dict = {
        "source_tag": clean_env(args.source_tag),
        "sample_cards": [],
        "career_lenses": [],
        "bio_structures": [],
        "audit_summary": {"rejected_count": 0},
    }
    if args.input:
        raw = json.loads(args.input.read_text(encoding="utf-8"))
        if isinstance(raw, list) and raw and isinstance(raw[0], dict) and "mother_track_id" not in raw[0]:
            cards, st = convert_raw_rows_to_candidates(
                raw,
                args.mother_track,
                stem_label=args.input.stem,
                min_reads=args.min_reads,
            )
            pack["sample_cards"] = cards
            pack["audit_summary"] = st
        elif isinstance(raw, list):
            pack["sample_cards"] = raw
        elif isinstance(raw, dict):
            pack["sample_cards"] = raw.get("sample_cards") or []
            pack["career_lenses"] = raw.get("career_lenses") or []
            pack["bio_structures"] = raw.get("bio_structures") or []
    elif args.csv:
        cards, st = convert_csv_rows_to_candidates(args.csv, args.mother_track, min_reads=args.min_reads)
        print(f"CSV Audit: {st}", file=sys.stderr)
        pack["sample_cards"] = cards
        pack["audit_summary"] = st

    cleaned_cards = []
    all_errors: list[str] = []
    for c in pack["sample_cards"]:
        c_clean = json.loads(clean_env(json.dumps(c, ensure_ascii=False)))
        errs = validate_card_entry(c_clean)
        if errs:
            all_errors.extend(errs)
        else:
            cleaned_cards.append(c_clean)

    if all_errors:
        for e in all_errors:
            print(f"[REJECTED] {e}", file=sys.stderr)
        return 1

    pack["sample_cards"] = cleaned_cards
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(pack, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Validated pack ready ({len(cleaned_cards)} cards) -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
