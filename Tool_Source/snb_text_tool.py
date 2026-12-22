"""
Skull and Bones — TEXT TOOL (Flego)
Priamy export a import herných textov (.forge / Anvil LocalizationPackage)
a automatická tvorba mikropatchu (DataPC_asset_patch_<oficiálny_max + 1>.forge).

Zdieľajú sa LEN 3 súbory (bez BALICEK_NA_ZDIELANIE a bez manifestu):
  1. SkullAndBones_TEXT_TOOL_Flego.exe
  2. ORIGINAL.TXT
  3. PREKLAD.TXT (preložený)

2-krokový režim (podľa štandardu Flego):
  - Spustenie BEZ ORIGINAL.TXT / PREKLAD.TXT:
      -> Načíta najnovšie oficiálne herné texty (ignoruje starý Flego mikropatch)
      -> Ak existuje uložená prekladová pamäť (tm_<lang>.json), ponúkne prenos prekladu
      -> Zapíše čisté ORIGINAL.TXT a PREKLAD.TXT
  - Spustenie S ORIGINAL.TXT aj PREKLAD.TXT:
      -> Zistí jazyk aj presné aktívne balíky z DataPC.forge na danom PC
      -> Overí tagy, zakóduje len zmenené tabuľky do presnej pôvodnej veľkosti
      -> Odstráni prípadný starý Flego mikropatch a nainštaluje nový
         DataPC_asset_patch_<oficiálny_max + 1>.forge priamo do priečinka hry
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
from collections import Counter, OrderedDict
from typing import Dict, List, Optional, Tuple

from snb_forge_io import (
    ActiveFontAsset,
    ActiveLocPack,
    IomZipReader,
    build_micropatch_forge,
    compute_asset_fid,
    discover_active_locpacks,
    discover_active_ui_fonts,
    find_flego_micropatches,
    find_game_dir,
    install_cas_micropatch,
    is_datapc_flego_patched,
    patch_existing_forge_inplace,
    restore_flego_modifications,
)
from snb_font_patcher import build_sk_cz_font_assets
from snb_locpack_codec import (
    decode_localization_package,
    encode_localization_package,
)


_SKIP_PATTERNS = (
    re.compile(r"\[NOT RELEASED\]", re.IGNORECASE),
    re.compile(r"\[POST LAUNCH\]", re.IGNORECASE),
    re.compile(r"^\{\{"),
    re.compile(r"\bCONTEXT:\s*", re.IGNORECASE),
    re.compile(r"^[A-Z0-9_]+\s*\|\s*Y\d+S\d+\s*\|"),
)

_DOUBLE_BRACKET_RE = re.compile(r"\[\[[^\[\]]*\]\]")
_TAG_TOKEN_RE = re.compile(r"\[[A-Za-z0-9_]+\]|\{[A-Za-z0-9_]+\}|%(?:\.\d+)?[dfs]|</?(?:font|i)\b[^>]*>")


def _get_work_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.basename(here).lower() == "tool_source":
        return os.path.dirname(here)
    return here


def _get_tm_path(work_dir: str, lang: str) -> str:
    base = os.environ.get("LOCALAPPDATA") or work_dir
    tm_dir = os.path.join(base, "Flego_SnB_Tool")
    os.makedirs(tm_dir, exist_ok=True)
    safe_lang = re.sub(r"[^a-z0-9_-]", "_", lang.lower())
    return os.path.join(tm_dir, f"tm_{safe_lang}.json")


def _load_translation_memory(work_dir: str, lang: str) -> Dict[str, str]:
    path = _get_tm_path(work_dir, lang)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return {str(k): str(v) for k, v in data.items() if k != v and str(v).strip()}
    except Exception:
        pass
    return {}


def _save_translation_memory(work_dir: str, lang: str, new_pairs: Dict[str, str]) -> None:
    if not new_pairs:
        return
    path = _get_tm_path(work_dir, lang)
    merged = _load_translation_memory(work_dir, lang)
    for k, v in new_pairs.items():
        if k != v and v.strip():
            merged[k] = v
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(merged, f, ensure_ascii=False)
    os.replace(tmp, path)


def _pick_game_dir_dialog() -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        picked = filedialog.askdirectory(title="Vyber priečinok s hrou Skull and Bones")
        root.destroy()
        if picked and os.path.isdir(picked):
            return os.path.normpath(picked)
    except Exception:
        pass
    return None


def _resolve_game_dir(explicit: Optional[str], allow_backup_only: bool = False) -> str:
    if explicit:
        norm = os.path.normpath(explicit)
        if os.path.isdir(norm) and os.path.isfile(os.path.join(norm, "DataPC.forge")):
            return norm
        if allow_backup_only and os.path.isdir(norm) and any(
            fn.lower().startswith("datapc_asset_patch_") for fn in os.listdir(norm)
        ):
            return norm
        raise SystemExit(f'[CHYBA] Zadaný priečinok "{norm}" neobsahuje DataPC.forge.')
    gdir = find_game_dir(None)
    if gdir:
        return gdir
    print("[!] Priečinok hry Skull and Bones sa nepodarilo nájsť automaticky.")
    picked = _pick_game_dir_dialog()
    if picked and find_game_dir(picked):
        return picked
    raise SystemExit('[CHYBA] Zadaj platnú cestu k hre cez --game-dir "Cesta\\k\\Skull and Bones".')


def _is_translatable(text: str) -> bool:
    if not text:
        return False
    s = text.strip()
    if not s:
        return False
    if not any(ch.isalpha() for ch in s):
        return False
    for rx in _SKIP_PATTERNS:
        if rx.search(s):
            return False
    return True


def _escape_line(text: str) -> str:
    return text.replace("\\", "\\\\").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def _unescape_line(line: str) -> str:
    out: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            nxt = line[i + 1]
            if nxt == "n":
                out.append("\n")
                i += 2
                continue
            if nxt == "\\":
                out.append("\\")
                i += 2
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _read_lines_exact(path: str) -> List[str]:
    """Číta riadky bezpečne len podľa \\n / \\r\\n (nerozbije Unicode oddeľovače ako str.splitlines())."""
    with open(path, "r", encoding="utf-8-sig") as f:
        return [ln.rstrip("\r\n") for ln in f]


def _validate_tags_diff(orig: str, trans: str) -> Optional[Tuple[List[str], List[str]]]:
    """
    Porovná technické tagy/premenné medzi originálom a prekladom.
    Dvojité hranaté zátvorky [[text]] (napr. [[scoffs]] -> [[posmieva sa]]) sa považujú
    za bežný zobrazovaný herný text a sú z kontroly vynechané (poškodené [[text] sa však zachytí).
    Vracia (chybajuce_v_preklade, navyse_v_preklade) alebo None pri zhode.
    """
    o_clean = _DOUBLE_BRACKET_RE.sub("", orig)
    t_clean = _DOUBLE_BRACKET_RE.sub("", trans)
    o_cnt = Counter(_TAG_TOKEN_RE.findall(o_clean))
    t_cnt = Counter(_TAG_TOKEN_RE.findall(t_clean))
    missing = sorted((o_cnt - t_cnt).elements())
    extra = sorted((t_cnt - o_cnt).elements())
    if missing or extra:
        return (missing, extra)
    return None


def _validate_tags(orig: str, trans: str) -> Optional[str]:
    diff = _validate_tags_diff(orig, trans)
    if diff is None:
        return None
    missing, extra = diff
    parts: List[str] = []
    if missing:
        parts.append(f"chýba={missing}")
    if extra:
        parts.append(f"navyše={extra}")
    return ", ".join(parts)


def _format_tag_diff_summary(missing: List[str], extra: List[str]) -> str:
    parts: List[str] = []
    if missing:
        parts.append(f"chýba={missing}")
    if extra:
        parts.append(f"navyše={extra}")
    return ", ".join(parts)


def _write_tag_report(
    work_dir: str,
    report_items: List[Tuple[int, List[str], List[str], str, str]],
) -> Optional[str]:
    """
    Zapíše prehľadný report rozdielov v tagoch/premenných do TAG_REPORT.txt.
    Ak je zoznam prázdny, odstráni prípadný starý TAG_REPORT.txt a vráti None.
    """
    report_path = os.path.join(work_dir, "TAG_REPORT.txt")
    if not report_items:
        if os.path.isfile(report_path):
            try:
                os.remove(report_path)
            except OSError:
                pass
        return None

    trans_path = os.path.join(work_dir, "PREKLAD.TXT")
    lines: List[str] = [
        "============================================================",
        "  Skull and Bones — REPORT ROZDIELOV V HERNÝCH TAGOCH/PREMENNÝCH",
        "============================================================",
        f"Súbor prekladu : {trans_path}",
        f"Počet rozdielov: {len(report_items)}",
        "Poznámka       : [[text]] (napr. [[scoffs]] ; [[posmieva sa]])",
        "                 je bežný herný text a NIE je vyhodnotený ako chyba.",
        "                 Čísla riadkov zodpovedajú priamo ORIGINAL.TXT a PREKLAD.TXT.",
        "============================================================",
        "",
    ]

    for line_no, missing, extra, o_esc, t_esc in report_items:
        lines.append(f"Riadok {line_no}")
        if missing:
            lines.append(f"  Chýba v preklade : {', '.join(missing)}")
        if extra:
            lines.append(f"  Navyše v preklade: {', '.join(extra)}")
        lines.append(f"  ORIGINAL : {o_esc}")
        lines.append(f"  PREKLAD  : {t_esc}")
        lines.append("")

    with open(report_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines))
    return report_path


def _collect_tag_issues(
    orig_lines: List[str],
    trans_lines: List[str],
) -> Tuple[Dict[str, str], List[Tuple[int, List[str], List[str], str, str]]]:
    replacements: Dict[str, str] = {}
    report_items: List[Tuple[int, List[str], List[str], str, str]] = []
    for idx, (o_esc, t_esc) in enumerate(zip(orig_lines, trans_lines)):
        orig = _unescape_line(o_esc)
        trans = _unescape_line(t_esc)
        if trans != orig:
            diff = _validate_tags_diff(orig, trans)
            if diff is not None:
                missing, extra = diff
                report_items.append((idx + 1, missing, extra, o_esc, t_esc))
            replacements[orig] = trans
    return replacements, report_items


def _report_tag_issues(
    work_dir: str,
    report_items: List[Tuple[int, List[str], List[str], str, str]],
) -> Optional[str]:
    report_path = _write_tag_report(work_dir, report_items)
    if report_items:
        print(f"[UPOZORNENIE] Nájdených {len(report_items)} rozdielov v herných tagoch/premenných:")
        for line_no, missing, extra, _, _ in report_items[:10]:
            print(f"  - Riadok {line_no}: {_format_tag_diff_summary(missing, extra)}")
        if len(report_items) > 10:
            print(f"  ... a ďalších {len(report_items) - 10} upozornení.")
        if report_path:
            print(f"  -> Detailný report pre rýchlu opravu uložený do: {report_path}")
    else:
        print("[OK] Kontrola herných tagov/premenných: 0 rozdielov ([[text]] sa nepočíta ako chyba).")
    return report_path


def _filter_packages_for_lang(
    all_packs: List[ActiveLocPack], lang: str, include_censored: bool = True
) -> List[ActiveLocPack]:
    lang_low = lang.lower()
    selected = [p for p in all_packs if p.lang_code == lang_low]
    if lang_low == "en" and include_censored:
        selected.extend(p for p in all_packs if p.lang_code == "en-censored")
    return selected


def _read_pack_records(pack: ActiveLocPack) -> List[Tuple[int, List[Tuple[int, str]]]]:
    with IomZipReader(pack.forge_path) as r:
        blob = r.read_at(pack.data_offset, pack.target_size)
    return decode_localization_package(blob)


def _detect_lang_from_original(
    all_packs: List[ActiveLocPack],
    orig_lines: List[str],
    explicit_lang: Optional[str],
) -> str:
    if explicit_lang:
        return explicit_lang.lower()

    # Rýchla autodetekcia jazyka z prvých 200 unikátnych riadkov ORIGINAL.TXT (bez potreby manifestu!)
    sample = {_unescape_line(ln) for ln in orig_lines[:200]}
    best_lang = "en"
    best_hits = -1

    # Najprv skontrolujeme angličtinu ako hlavnú prioritu
    lang_order = ["en"] + sorted({p.lang_code for p in all_packs if p.lang_code not in ("en", "en-censored")})
    for lc in lang_order:
        main_packs = [p for p in all_packs if p.lang_code == lc and p.sub_idx == 0]
        if not main_packs:
            continue
        # Porovnáme najväčší hlavný balík jazyka
        main_p = max(main_packs, key=lambda x: x.target_size)
        recs = _read_pack_records(main_p)
        texts = {txt for _, subs in recs for _, txt in subs}
        hits = len(sample & texts)
        if hits > best_hits:
            best_hits = hits
            best_lang = lc
        if lc == "en" and hits >= min(40, len(sample) // 3):
            return "en"

    return best_lang


def _load_existing_translations(work_dir: str) -> Dict[str, str]:
    mapping: Dict[str, str] = {}
    orig_path = os.path.join(work_dir, "ORIGINAL.TXT")
    trans_path = os.path.join(work_dir, "PREKLAD.TXT")
    if not (os.path.isfile(orig_path) and os.path.isfile(trans_path)):
        return mapping
    o_lines = _read_lines_exact(orig_path)
    t_lines = _read_lines_exact(trans_path)
    if len(o_lines) == len(t_lines):
        for o, t in zip(o_lines, t_lines):
            uo, ut = _unescape_line(o), _unescape_line(t)
            if ut != uo:
                mapping[uo] = ut
    return mapping


def _cleanup_old_flego_micropatches(game_dir: str, keep_path: Optional[str] = None) -> int:
    removed = 0
    keep_abs = os.path.abspath(keep_path) if keep_path else None
    for p in find_flego_micropatches(game_dir):
        if keep_abs and os.path.abspath(p) == keep_abs:
            continue
        try:
            os.remove(p)
            print(f"[*] Odstránený starý Flego mikropatch: {os.path.basename(p)}")
            removed += 1
        except OSError as exc:
            print(f"[UPOZORNENIE] Nepodarilo sa odstrániť {os.path.basename(p)}: {exc}")
    return removed


def cmd_list_langs(game_dir: str) -> None:
    packs, max_patch, _ = discover_active_locpacks(game_dir, progress_cb=print)
    stale = find_flego_micropatches(game_dir)
    dp_patched = is_datapc_flego_patched(game_dir, os.path.join(game_dir, "DataPC.forge"))
    extra_live = os.path.join(game_dir, "DataPC_extra.forge")
    extra_patched = is_datapc_flego_patched(game_dir, extra_live) if os.path.isfile(extra_live) else False
    print(f"\n[+] Nájdených {len(packs)} aktívnych lokalizačných balíkov (najnovší oficiálny patch: {max_patch})")
    if stale:
        print(f"    Nainštalovaný Flego mikropatch: {', '.join(os.path.basename(p) for p in stale)}")
    print(f"    Stav DataPC.forge deskriptorov       : {'AKTÍVNY Flego preklad' if dp_patched else 'originál (neupravený)'}")
    if os.path.isfile(extra_live):
        print(f"    Stav DataPC_extra.forge deskriptorov : {'AKTÍVNE Flego fonty' if extra_patched else 'originál (neupravený)'}")
    print()
    print(f"  {'Jazyk':<12} {'Názov balíka':<44} {'FileID':<18} {'Veľkosť':>10} {'Archív'}")
    print("  " + "-" * 116)
    for p in packs:
        print(
            f"  {p.lang_code:<12} {p.name:<44} 0x{p.file_id:016x} "
            f"{p.target_size:>9,} B  {p.forge_name}"
        )


def cmd_export(
    work_dir: str,
    game_dir: str,
    lang: str,
    include_censored: bool,
    mode: str,  # "fresh" | "update" | "auto"
    use_tm: bool,
    no_tm: bool,
    no_pause: bool,
) -> None:
    existing: Dict[str, str] = {}

    if mode == "update":
        if not no_tm:
            existing.update(_load_translation_memory(work_dir, lang))
        existing.update(_load_existing_translations(work_dir))
        if not no_tm and existing:
            _save_translation_memory(work_dir, lang, existing)
    elif mode == "auto" and not no_tm:
        tm = _load_translation_memory(work_dir, lang)
        if tm:
            carry = use_tm
            if not carry and not no_pause and sys.stdin and sys.stdin.isatty():
                ans = input(
                    f"[?] Nájdená uložená prekladová pamäť ({len(tm):,} viet).\n"
                    "    Preniesť doterajší preklad do nového PREKLAD.TXT? [A/n]: "
                ).strip().lower()
                carry = ans in ("", "a", "y", "ano", "áno", "yes")
            if carry:
                existing.update(tm)

    all_packs, max_patch, _ = discover_active_locpacks(game_dir, progress_cb=print)
    selected = _filter_packages_for_lang(all_packs, lang, include_censored=include_censored)
    if not selected:
        raise SystemExit(
            f"[CHYBA] Pre jazyk '{lang}' sa nenašli žiadne aktívne balíky v DataPC.forge. Použi --list-langs."
        )

    print(f"[*] Exportujem {len(selected)} aktívnych tabuliek pre jazyk '{lang}' (oficiálny patch_{max_patch}):")
    unique_texts: "OrderedDict[str, None]" = OrderedDict()
    total_raw = 0

    for pack in selected:
        recs = _read_pack_records(pack)
        count_pack = 0
        for _, subs in recs:
            for _, txt in subs:
                total_raw += 1
                count_pack += 1
                if _is_translatable(txt):
                    unique_texts[txt] = None
        print(f"    - {pack.name:<42s} ({pack.forge_name}, {count_pack:>6,} reťazcov, {pack.target_size:>9,} B)")

    orig_path = os.path.join(work_dir, "ORIGINAL.TXT")
    trans_path = os.path.join(work_dir, "PREKLAD.TXT")

    orig_lines: List[str] = []
    trans_lines: List[str] = []
    preserved = 0
    for txt in unique_texts.keys():
        orig_lines.append(_escape_line(txt))
        if txt in existing:
            trans_lines.append(_escape_line(existing[txt]))
            preserved += 1
        else:
            trans_lines.append(_escape_line(txt))

    with open(orig_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(orig_lines) + "\n")
    with open(trans_path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(trans_lines) + "\n")

    new_untranslated = len(orig_lines) - preserved
    next_mp_name = f"DataPC_asset_patch_{max_patch + 1:02d}.forge"
    print("\n============================================================")
    print(f"[OK] Export dokončený! (jazyk: {lang}, oficiálny základ: patch_{max_patch})")
    print(f"     Celkom reťazcov v balíkoch   : {total_raw:,}")
    print(f"     Unikátnych na preklad        : {len(orig_lines):,} (zachované všetky tagy)")
    if existing:
        print(f"     Prenesených z pamäte/prekladu: {preserved:,}")
        print(f"     Zostáva preložiť (nové vety) : {new_untranslated:,}")
    print(f"     Cieľový mikropatch po importe: {next_mp_name}")
    print(f"     ORIGINAL.TXT (neupravuj)     : {orig_path}")
    print(f"     PREKLAD.TXT  (prelož tento)  : {trans_path}")
    print("============================================================")


def _read_font_blob(asset: ActiveFontAsset) -> bytes:
    with IomZipReader(asset.forge_path) as r:
        return r.read_at(asset.data_offset, asset.target_size)


def cmd_import(
    work_dir: str,
    game_dir: str,
    mode: str,
    explicit_lang: Optional[str],
    include_censored: bool,
    strip_diacritics: bool,
    no_fonts: bool,
    no_install: bool,
    no_tm: bool,
    force: bool,
) -> None:
    orig_path = os.path.join(work_dir, "ORIGINAL.TXT")
    trans_path = os.path.join(work_dir, "PREKLAD.TXT")
    if not (os.path.isfile(orig_path) and os.path.isfile(trans_path)):
        raise SystemExit("[CHYBA] Chýba ORIGINAL.TXT alebo PREKLAD.TXT. Spusti najprv export.")

    orig_lines = _read_lines_exact(orig_path)
    trans_lines = _read_lines_exact(trans_path)

    if len(orig_lines) != len(trans_lines):
        raise SystemExit(
            f"[CHYBA] Počet riadkov nesedí! ORIGINAL.TXT={len(orig_lines)}, PREKLAD.TXT={len(trans_lines)}.\n"
            "Oprav PREKLAD.TXT tak, aby mal presne rovnaký počet riadkov."
        )

    replacements, report_items = _collect_tag_issues(orig_lines, trans_lines)
    _report_tag_issues(work_dir, report_items)

    if not replacements and not force:
        print("[!] V PREKLAD.TXT zatiaľ nie sú žiadne preložené (zmenené) riadky oproti ORIGINAL.TXT.")
        print("    Prelož najprv texty v PREKLAD.TXT alebo použi --force na testovacie zabalenie.")
        return

    print(f"[*] Načítaných {len(replacements):,} preložených unikátnych reťazcov.")
    all_packs, max_patch, latest_patch_path = discover_active_locpacks(game_dir, progress_cb=print)

    lang = _detect_lang_from_original(all_packs, orig_lines, explicit_lang)
    print(f"[*] Zvolený jazyk na import: {lang} (najnovší oficiálny patch: {max_patch})")

    if not no_tm and replacements:
        _save_translation_memory(work_dir, lang, replacements)

    selected = _filter_packages_for_lang(all_packs, lang, include_censored=include_censored)
    if not selected:
        raise SystemExit(f"[CHYBA] Nenašli sa aktívne balíky pre jazyk '{lang}'.")

    encoded_packs: List[Tuple[ActiveLocPack, bytes]] = []
    for pack in selected:
        recs = _read_pack_records(pack)
        hits = 0
        new_recs: List[Tuple[int, List[Tuple[int, str]]]] = []
        for sid, subs in recs:
            new_subs: List[Tuple[int, str]] = []
            for sub_id, txt in subs:
                if txt in replacements:
                    new_subs.append((sub_id, replacements[txt]))
                    hits += 1
                else:
                    new_subs.append((sub_id, txt))
            new_recs.append((sid, new_subs))

        if hits == 0 and not force:
            print(f"    - {pack.name:<42s}: bez zmien (vynechávam z mikropatchu)")
            continue

        target_sz = None if mode == "micropatch" else pack.target_size
        budget_info = "dynamická CAS veľkosť" if target_sz is None else f"limit {target_sz:,} B"
        print(f"[*] Kódujem {pack.name} ({hits:,} zmien, {budget_info})...")
        blob, stats = encode_localization_package(
            new_recs,
            target_size=target_sz,
            strip_diacritics=strip_diacritics,
            verify=True,
        )
        print(
            f"    [OK] size={stats['final_size']:,} B "
            f"(banky={stats['banks']}, uzly={stats['nodes']}, thresh=0x{stats['thresh']:02x}, "
            f"max_bank={stats['max_bank_bytes']:,} B, round-trip OK!)"
        )
        encoded_packs.append((pack, blob))

    if not encoded_packs:
        print("[!] Žiadny z aktívnych balíkov neobsahuje zmenené texty.")
        return

    extra_font_assets: List[Tuple[int, bytes]] = []
    if mode == "micropatch" and not no_fonts:
        print()
        font_map = discover_active_ui_fonts(game_dir, progress_cb=print)
        extra_font_assets, _ = build_sk_cz_font_assets(
            font_map,
            _read_font_blob,
            progress_cb=print,
        )

    if mode == "micropatch":
        patch_filename = f"DataPC_asset_patch_{max_patch + 1:02d}.forge"
        if no_install:
            out_forge = os.path.join(work_dir, patch_filename)
            modified_assets = [
                (fid, fid, blob)
                for _, blob in encoded_packs
                for fid in (compute_asset_fid(blob),)
            ]
            for _, blob in extra_font_assets:
                fid = compute_asset_fid(blob)
                modified_assets.append((fid, fid, blob))
            print(f"\n[*] Zostavujem minimálny CAS mikropatch (bez inštalácie): {patch_filename} ...")
            build_micropatch_forge(out_forge, latest_patch_path, modified_assets)
        else:
            print(f"\n[*] Inštalujem CAS mikropatch: {patch_filename} + aktualizácia DataPC.forge, DataPC_extra.forge a streaminginstall.ini ...")
            out_forge = install_cas_micropatch(
                game_dir,
                latest_patch_path,
                max_patch,
                encoded_packs,
                extra_descriptor_assets=extra_font_assets,
            )
    else:
        patch_filename = os.path.basename(latest_patch_path)
        out_forge = os.path.join(work_dir, patch_filename) if no_install else latest_patch_path
        modified_assets = [(pack.file_id, pack.uid, blob) for pack, blob in encoded_packs]
        print(f"\n[*] Vytváram in-place patch založený na: {patch_filename} ...")
        patch_existing_forge_inplace(
            latest_patch_path,
            out_forge,
            modified_assets,
            create_backup=not no_install,
        )

    forge_sz = os.path.getsize(out_forge)
    status_label = "uložený vedľa nástroja (--no-install)" if no_install else "nainštalovaný do hry"
    print("\n============================================================")
    print(f"[OK] Mikropatch úspešne vytvorený, overený self-checkom a {status_label}!")
    print(f"     Režim    : {mode}")
    print(f"     Súbor    : {out_forge} ({forge_sz:,} B / {forge_sz / (1024*1024):.2f} MB)")
    print(f"     Balíky   : {len(encoded_packs)} upravené / {len(selected)} aktívnych")
    if extra_font_assets:
        print(f"     Fonty    : {len(extra_font_assets)} upravené (plná SK + CZ diakritika 40/40 znakov)")
    if mode == "micropatch" and not no_install:
        print("     Registr. : DataPC.forge + DataPC_extra.forge (Adler-32 OK) + streaminginstall.ini")
        print("     Záloha   : _FLEGO_BACKUP\\DataPC.forge.bak + DataPC_extra.forge.bak + streaminginstall.ini.bak")
    print("     Obnova   : spusti nástroj s --restore")
    print("============================================================")


def cmd_check_tags(work_dir: str) -> None:
    orig_path = os.path.join(work_dir, "ORIGINAL.TXT")
    trans_path = os.path.join(work_dir, "PREKLAD.TXT")
    if not (os.path.isfile(orig_path) and os.path.isfile(trans_path)):
        raise SystemExit("[CHYBA] Chýba ORIGINAL.TXT alebo PREKLAD.TXT.")

    orig_lines = _read_lines_exact(orig_path)
    trans_lines = _read_lines_exact(trans_path)
    if len(orig_lines) != len(trans_lines):
        raise SystemExit(
            f"[CHYBA] Počet riadkov nesedí! ORIGINAL.TXT={len(orig_lines)}, PREKLAD.TXT={len(trans_lines)}."
        )

    replacements, report_items = _collect_tag_issues(orig_lines, trans_lines)
    print(f"[*] Skontrolovaných {len(replacements):,} preložených riadkov (celkom {len(orig_lines):,}).")
    _report_tag_issues(work_dir, report_items)


def cmd_restore(game_dir: str) -> None:
    restored = restore_flego_modifications(game_dir)
    if restored == 0:
        print("[*] Priečinok hry je čistý (žiadne zálohy ani Flego mikropatche).")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Skull and Bones — TEXT TOOL (Flego): Export/Import & automatický .forge mikropatch"
    )
    parser.add_argument("--game-dir", help="Cesta k priečinku s hrou Skull and Bones")
    parser.add_argument("--work-dir", help="Pracovný priečinok pre ORIGINAL.TXT / PREKLAD.TXT")
    parser.add_argument("--lang", default=None, help="Jazyk (predvolene: autodetekcia pri importe, 'en' pri exporte)")
    parser.add_argument("--include-censored", action="store_true", help="Zahrnúť aj English(Censored) tabuľky (predvolene zapnuté)")
    parser.add_argument("--no-censored", action="store_true", help="Nezahrnovať English(Censored) tabuľky")
    parser.add_argument("--list-langs", action="store_true", help="Vypíše všetky aktívne lokalizačné balíky z DataPC.forge")
    parser.add_argument("--check-tags", action="store_true", help="Skontroluje tagy/premenné v PREKLAD.TXT a vytvorí TAG_REPORT.txt")
    parser.add_argument("--export", action="store_true", help="Vynútiť export do ORIGINAL.TXT a PREKLAD.TXT")
    parser.add_argument("--fresh", action="store_true", help="Pri exporte neprenášať preklady z prekladovej pamäte")
    parser.add_argument("--use-tm", action="store_true", help="Automaticky preniesť uložené preklady z prekladovej pamäte")
    parser.add_argument("--no-tm", action="store_true", help="Nečítať ani neukladať prekladovú pamäť")
    parser.add_argument("--update", action="store_true", help="Aktualizovať ORIGINAL.TXT a PREKLAD.TXT so zachovaním prekladu")
    parser.add_argument("--import", dest="do_import", action="store_true", help="Vynútiť import a inštaláciu mikropatchu")
    parser.add_argument(
        "--mode",
        choices=("micropatch", "inplace"),
        default="micropatch",
        help="micropatch = nový DataPC_asset_patch_<N+1>.forge (predvolené); inplace = úprava najnovšieho patch_*.forge so zálohou",
    )
    parser.add_argument("--strip-diacritics", action="store_true", help="Odstrániť slovenskú/českú diakritiku pred zabalením")
    parser.add_argument("--no-fonts", action="store_true", help="Neupravovať herné fonty a SDF atlasy pre SK/CZ diakritiku")
    parser.add_argument("--no-install", action="store_true", help="Vytvoriť mikropatch len do pracovného priečinka (nemeniť priečinok hry)")
    parser.add_argument("--restore", action="store_true", help="Odstrániť Flego mikropatch / obnoviť pôvodný .forge zo zálohy .bak")
    parser.add_argument("--force", action="store_true", help="Zabaliť aj bez zmenených riadkov (pre technický test)")
    parser.add_argument("--no-pause", action="store_true", help="Nečakať na Enter ani na interaktívnu otázku")
    args = parser.parse_args()

    work_dir = os.path.abspath(args.work_dir) if args.work_dir else _get_work_dir()
    os.makedirs(work_dir, exist_ok=True)

    print("============================================================")
    print("  Skull and Bones — TEXT TOOL (Flego) | Forge Mikropatch")
    print("============================================================\n")

    include_censored = not args.no_censored
    exit_code = 0

    try:
        if args.list_langs:
            cmd_list_langs(_resolve_game_dir(args.game_dir))
        elif args.check_tags:
            cmd_check_tags(work_dir)
        elif args.restore:
            cmd_restore(_resolve_game_dir(args.game_dir, allow_backup_only=True))
        elif args.update:
            cmd_export(
                work_dir,
                _resolve_game_dir(args.game_dir),
                args.lang or "en",
                include_censored,
                mode="update",
                use_tm=True,
                no_tm=args.no_tm,
                no_pause=args.no_pause,
            )
        elif args.export:
            cmd_export(
                work_dir,
                _resolve_game_dir(args.game_dir),
                args.lang or "en",
                include_censored,
                mode="fresh" if args.fresh else "auto",
                use_tm=args.use_tm,
                no_tm=args.no_tm,
                no_pause=args.no_pause,
            )
        elif args.do_import:
            cmd_import(
                work_dir,
                _resolve_game_dir(args.game_dir),
                args.mode,
                args.lang,
                include_censored,
                args.strip_diacritics,
                args.no_fonts,
                args.no_install,
                args.no_tm,
                args.force,
            )
        else:
            orig_ok = os.path.isfile(os.path.join(work_dir, "ORIGINAL.TXT"))
            trans_ok = os.path.isfile(os.path.join(work_dir, "PREKLAD.TXT"))
            if orig_ok and trans_ok:
                print("[*] Nájdené ORIGINAL.TXT a PREKLAD.TXT -> 2. krok (import & mikropatch)...\n")
                cmd_import(
                    work_dir,
                    _resolve_game_dir(args.game_dir),
                    args.mode,
                    args.lang,
                    include_censored,
                    args.strip_diacritics,
                    args.no_fonts,
                    args.no_install,
                    args.no_tm,
                    args.force,
                )
            else:
                print("[*] Spustenie bez ORIGINAL.TXT / PREKLAD.TXT -> 1. krok (export najnovších textov z hry)...\n")
                cmd_export(
                    work_dir,
                    _resolve_game_dir(args.game_dir),
                    args.lang or "en",
                    include_censored,
                    mode="fresh" if args.fresh else "auto",
                    use_tm=args.use_tm,
                    no_tm=args.no_tm,
                    no_pause=args.no_pause,
                )
    except SystemExit as exc:
        code = exc.code
        if isinstance(code, str) and code:
            print(f"\n{code}", file=sys.stderr)
            exit_code = 1
        elif isinstance(code, int):
            exit_code = code
        else:
            exit_code = 1 if code else 0
    except Exception as exc:
        import traceback

        print(f"\n[CHYBA] Operácia zlyhala: {exc}", file=sys.stderr)
        traceback.print_exc()
        exit_code = 1
    finally:
        if not args.no_pause and sys.stdin and sys.stdin.isatty():
            input("\nStlač Enter pre ukončenie...")

    if exit_code != 0:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
