"""
Skull and Bones — Úprava herných fontov (plná podpora slovenskej a českej diakritiky).

Rieši dve príčiny chybného vykresľovania SK/CZ znakov v hre:
  1. V TTF fonte SplinteredLiberty.ttf chýba 18 znakov: čďĺľňŕřťůČĎĹĽŇŔŘŤŮ.
     -> Syntetizuje ich priamo z existujúcich obrysov a znamienok (caron, acute, ring, quoteright).
  2. V predpečených SDF atlasoch PHXFD/GFOF (NotoSansCJK-Medium_Primary_Base pre SplinteredLiberty
     a NotoSansCJK-Regular_Secondary_Base pre BarlowCondensed-Regular) chýba v Slote 0 tých istých
     18 znakov. Dvanásť z nich (čďňřťůČĎŇŘŤŮ) hra fallbackom ťahala z ALL-CAPS fontu AgencyGothicCT
     (preto sa uprostred slov zobrazovali veľké písmená), zvyšných 6 (ĺĹľĽŕŔ) nebolo nikde (obdĺžnik █).
     -> Vygeneruje presné 8-bitové SDF bitmapy do Slotu 0 (zoradené podľa (-bmp_h, -cp)) a odstráni
        ALL-CAPS duplikáty zo zvyšných slotov.
"""

from __future__ import annotations

import io
import math
import struct
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from fontTools.pens.recordingPen import DecomposingRecordingPen, RecordingPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont


SK_CZ_CHARS = "áäčďéěíĺľňóôŕřšťúůýžÁÄČĎÉĚÍĹĽŇÓÔŔŘŠŤÚŮÝŽ"
SK_CZ_EXTENDED = SK_CZ_CHARS


def encode_uleb128(val: int) -> bytes:
    """Zakóduje nezáporné celé číslo do formátu ULEB128."""
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def _replay_transformed(
    glyph_set,
    glyph_name: str,
    dest_pen,
    matrix: Tuple[float, float, float, float, float, float],
) -> None:
    rec = RecordingPen()
    glyph_set[glyph_name].draw(rec)
    tpen = TransformPen(dest_pen, matrix)
    rec.replay(tpen)


def _build_composite_flat_glyph(
    glyph_set,
    base_name: str,
    accent_name: str,
    accent_matrix: Tuple[float, float, float, float, float, float],
):
    pen = TTGlyphPen(None)
    _replay_transformed(glyph_set, base_name, pen, (1, 0, 0, 1, 0, 0))
    _replay_transformed(glyph_set, accent_name, pen, accent_matrix)
    return pen.glyph()


def patch_splintered_liberty_ttf(ttf_bytes: bytes) -> bytes:
    """
    Syntetizuje 18 chýbajúcich SK + CZ glyfov (čďĺľňŕřťůČĎĹĽŇŔŘŤŮ) do SplinteredLiberty.ttf
    ako jednoduché kontúrové TrueType glyfy (100 % kompatibilné s herným aj SDF rasterizérom).
    """
    tt = TTFont(io.BytesIO(ttf_bytes))
    glyf = tt["glyf"]
    hmtx = tt["hmtx"].metrics
    glyph_set = tt.getGlyphSet()
    cmap_best = tt.getBestCmap()

    # Parametre pre quoteright (bounds 31..171, y=525..764), škála 0.85
    qs = 0.85

    def _qmat(target_x: float, target_y_top: float) -> Tuple[float, float, float, float, float, float]:
        tx = round(target_x - qs * 31.0)
        ty = round(target_y_top - qs * 764.0)
        return (qs, 0.0, 0.0, qs, float(tx), float(ty))

    # (codepoint, glyph_name, base_name, accent_name, accent_matrix, advance_width)
    specs: List[Tuple[int, str, str, str, Tuple[float, float, float, float, float, float], int]] = [
        # Caron (bounds 65..344, y=526..657)
        (0x010D, "ccaron", "c", "caron", (1, 0, 0, 1, 20, 0), 423),
        (0x010C, "Ccaron", "C", "caron", (1, 0, 0, 1, 25, 272), 452),
        (0x010E, "Dcaron", "D", "caron", (1, 0, 0, 1, 32, 272), 468),
        (0x0148, "ncaron", "n", "caron", (1, 0, 0, 1, 19, 0), 427),
        (0x0147, "Ncaron", "N", "caron", (1, 0, 0, 1, 38, 272), 478),
        (0x0159, "rcaron", "r", "caron", (1, 0, 0, 1, 4, 0), 386),
        (0x0158, "Rcaron", "R", "caron", (1, 0, 0, 1, 20, 272), 457),
        (0x0164, "Tcaron", "T", "caron", (1, 0, 0, 1, 17, 272), 416),
        # Acute (bounds 71..295, y=526..659)
        (0x013A, "lacute", "l", "acute", (1, 0, 0, 1, -45, 272), 221),
        (0x0139, "Lacute", "L", "acute", (1, 0, 0, 1, -73, 272), 388),
        (0x0155, "racute", "r", "acute", (1, 0, 0, 1, 41, 0), 386),
        (0x0154, "Racute", "R", "acute", (1, 0, 0, 1, 57, 272), 457),
        # Ring (bounds 93..316, y=526..726)
        (0x016F, "uring", "u", "ring", (1, 0, 0, 1, 40, 0), 468),
        (0x016E, "Uring", "U", "ring", (1, 0, 0, 1, 51, 272), 492),
        # Apostrophe caron from quoteright scaled 0.85
        (0x010F, "dcaron", "d", "quoteright", _qmat(401, 774), 548),
        (0x013E, "lcaron", "l", "quoteright", _qmat(196, 774), 348),
        (0x013D, "Lcaron", "L", "quoteright", _qmat(175, 774), 388),
        (0x0165, "tcaron", "t", "quoteright", _qmat(264, 740), 405),
    ]

    glyph_order = list(tt.getGlyphOrder())
    new_cmap_entries: Dict[int, str] = {}
    added = 0

    for cp, gname, base_name, accent_name, mat, adv in specs:
        if cp in cmap_best:
            continue
        final_name = gname
        if final_name in glyph_order:
            final_name = f"uni{cp:04X}"
        g = _build_composite_flat_glyph(glyph_set, base_name, accent_name, mat)
        glyf[final_name] = g
        g.recalcBounds(glyf)
        hmtx[final_name] = (adv, int(g.xMin))
        if final_name not in glyph_order:
            glyph_order.append(final_name)
        new_cmap_entries[cp] = final_name
        added += 1

    if added > 0:
        tt.setGlyphOrder(glyph_order)
        for sub in tt["cmap"].tables:
            if sub.isUnicode():
                sub.cmap.update(new_cmap_entries)

    buf = io.BytesIO()
    tt.save(buf)
    tt.close()
    return buf.getvalue()


def _flatten_glyph_segments(tt: TTFont, glyph_name: str, scale: float, quad_steps: int = 8) -> Tuple[np.ndarray, np.ndarray]:
    """
    Rozloží glyf (vrátane kompozitných glyfov) na pole 2D úsečiek (A, B) v px súradniciach.
    Podporuje lineTo, qCurveTo (vrátane viacerých off-curve bodov a uzavretých slučiek) aj curveTo.
    """
    glyph_set = tt.getGlyphSet()
    pen = DecomposingRecordingPen(glyph_set)
    glyph_set[glyph_name].draw(pen)

    segs_a: List[Tuple[float, float]] = []
    segs_b: List[Tuple[float, float]] = []

    def add_seg(p0: Tuple[float, float], p1: Tuple[float, float]) -> None:
        if p0[0] != p1[0] or p0[1] != p1[1]:
            segs_a.append(p0)
            segs_b.append(p1)

    def add_quad(p0: Tuple[float, float], c: Tuple[float, float], p1: Tuple[float, float]) -> None:
        prev = p0
        for s in range(1, quad_steps + 1):
            t = s / quad_steps
            mt = 1.0 - t
            x = mt * mt * p0[0] + 2.0 * mt * t * c[0] + t * t * p1[0]
            y = mt * mt * p0[1] + 2.0 * mt * t * c[1] + t * t * p1[1]
            cur = (x, y)
            add_seg(prev, cur)
            prev = cur

    def add_cubic(
        p0: Tuple[float, float],
        c1: Tuple[float, float],
        c2: Tuple[float, float],
        p1: Tuple[float, float],
    ) -> None:
        prev = p0
        steps = max(quad_steps, 10)
        for s in range(1, steps + 1):
            t = s / steps
            mt = 1.0 - t
            x = (mt**3) * p0[0] + 3 * (mt**2) * t * c1[0] + 3 * mt * (t**2) * c2[0] + (t**3) * p1[0]
            y = (mt**3) * p0[1] + 3 * (mt**2) * t * c1[1] + 3 * mt * (t**2) * c2[1] + (t**3) * p1[1]
            cur = (x, y)
            add_seg(prev, cur)
            prev = cur

    start: Optional[Tuple[float, float]] = None
    cur: Optional[Tuple[float, float]] = None

    for op, pts in pen.value:
        if op == "moveTo":
            p = (pts[0][0] * scale, pts[0][1] * scale)
            start = p
            cur = p
        elif op == "lineTo":
            p = (pts[0][0] * scale, pts[0][1] * scale)
            if cur is not None:
                add_seg(cur, p)
            cur = p
        elif op == "qCurveTo":
            if not pts:
                continue
            if pts[-1] is None:
                # Uzavretá kontúra zložená výhradne z off-curve bodov
                offs = [(pt[0] * scale, pt[1] * scale) for pt in pts[:-1]]
                n = len(offs)
                if n == 0:
                    continue
                first_mid = ((offs[-1][0] + offs[0][0]) * 0.5, (offs[-1][1] + offs[0][1]) * 0.5)
                start = first_mid
                cur = first_mid
                for i in range(n):
                    c = offs[i]
                    nxt = offs[(i + 1) % n]
                    end = ((c[0] + nxt[0]) * 0.5, (c[1] + nxt[1]) * 0.5)
                    add_quad(cur, c, end)
                    cur = end
            else:
                if cur is None:
                    continue
                scaled = [(pt[0] * scale, pt[1] * scale) for pt in pts]
                on_end = scaled[-1]
                offs = scaled[:-1]
                if not offs:
                    add_seg(cur, on_end)
                    cur = on_end
                else:
                    for i in range(len(offs) - 1):
                        c = offs[i]
                        mid = ((c[0] + offs[i + 1][0]) * 0.5, (c[1] + offs[i + 1][1]) * 0.5)
                        add_quad(cur, c, mid)
                        cur = mid
                    add_quad(cur, offs[-1], on_end)
                    cur = on_end
        elif op == "curveTo":
            if cur is None:
                continue
            scaled = [(pt[0] * scale, pt[1] * scale) for pt in pts]
            if len(scaled) == 3:
                add_cubic(cur, scaled[0], scaled[1], scaled[2])
                cur = scaled[2]
        elif op == "closePath":
            if cur is not None and start is not None:
                add_seg(cur, start)
            cur = None
            start = None
        elif op == "endPath":
            cur = None
            start = None

    if not segs_a:
        return np.zeros((0, 2), dtype=np.float32), np.zeros((0, 2), dtype=np.float32)
    return np.array(segs_a, dtype=np.float32), np.array(segs_b, dtype=np.float32)


def rasterize_glyph_sdf(
    tt: TTFont,
    codepoint: int,
    font_px: float = 40.0,
    pad_px: float = 11.0,
    spread_px: float = 10.0,
) -> Tuple[float, float, float, float, float, int, int, bytes]:
    """
    Vygeneruje 8-bitovú signed-distance-field (SDF) bitmapu vo formáte Anvil GFOF.
    Vracia (adv_px, xmin, ymin, xmax, ymax, bmp_w, bmp_h, bitmap_bytes).
    """
    cmap = tt.getBestCmap()
    if codepoint not in cmap:
        raise KeyError(f"Znak U+{codepoint:04X} sa nenachádza vo fonte!")
    gname = cmap[codepoint]
    upm = float(tt["head"].unitsPerEm)
    scale = font_px / upm
    adv_px = float(tt["hmtx"].metrics[gname][0] * scale)

    seg_a, seg_b = _flatten_glyph_segments(tt, gname, scale=scale)
    if seg_a.shape[0] == 0:
        return adv_px, 0.0, 0.0, 0.0, 0.0, 0, 0, b""

    all_x = np.concatenate([seg_a[:, 0], seg_b[:, 0]])
    all_y = np.concatenate([seg_a[:, 1], seg_b[:, 1]])
    x0 = float(all_x.min())
    y0 = float(all_y.min())
    x1 = float(all_x.max())
    y1 = float(all_y.max())

    xmin = float(math.floor((x0 - pad_px) * 8.0) / 8.0)
    ymin = float(math.floor((y0 - pad_px) * 8.0) / 8.0)
    xmax = float(math.ceil((x1 + pad_px) * 8.0) / 8.0)
    ymax = float(math.ceil((y1 + pad_px) * 8.0) / 8.0)

    bmp_w = int(math.ceil(xmax - xmin)) + 1
    bmp_h = int(math.ceil(ymax - ymin)) + 1

    xs = xmin + (np.arange(bmp_w, dtype=np.float32) + 0.5) * ((xmax - xmin) / float(bmp_w))
    ys = ymax - (np.arange(bmp_h, dtype=np.float32) + 0.5) * ((ymax - ymin) / float(bmp_h))
    gx, gy = np.meshgrid(xs, ys)  # (bmp_h, bmp_w)
    px = gx.ravel()[:, None]      # (P, 1)
    py = gy.ravel()[:, None]      # (P, 1)

    ax = seg_a[:, 0][None, :]
    ay = seg_a[:, 1][None, :]
    bx = seg_b[:, 0][None, :]
    by = seg_b[:, 1][None, :]
    abx = bx - ax
    aby = by - ay
    ab2 = abx * abx + aby * aby
    ab2_safe = np.where(ab2 > 1e-12, ab2, 1.0)

    # Spracovanie po riadkových dávkach pre minimálnu pamäť aj pri zložitých glyfoch
    total_p = px.shape[0]
    min_d2 = np.full(total_p, np.inf, dtype=np.float32)
    winding = np.zeros(total_p, dtype=np.int32)
    batch = 512

    for s in range(0, total_p, batch):
        e = min(total_p, s + batch)
        p_x = px[s:e]
        p_y = py[s:e]

        # Najkratšia vzdialenosť bodu od každej úsečky
        t = ((p_x - ax) * abx + (p_y - ay) * aby) / ab2_safe
        t = np.clip(t, 0.0, 1.0)
        cx = ax + t * abx
        cy = ay + t * aby
        dx = p_x - cx
        dy = p_y - cy
        d2 = dx * dx + dy * dy
        min_d2[s:e] = d2.min(axis=1)

        # Non-zero winding rule (nezávislé od orientácie vonkajšej kontúry)
        cond_up = (ay <= p_y) & (by > p_y)
        cond_dn = (ay > p_y) & (by <= p_y)
        cross = abx * (p_y - ay) - aby * (p_x - ax)
        w = np.sum(cond_up & (cross > 0.0), axis=1, dtype=np.int32)
        w -= np.sum(cond_dn & (cross < 0.0), axis=1, dtype=np.int32)
        winding[s:e] = w

    dist = np.sqrt(min_d2)
    signed_dist = np.where(winding != 0, dist, -dist)
    sdf_u8 = np.clip(np.rint(127.5 + signed_dist * (127.5 / spread_px)), 0, 255).astype(np.uint8)
    return adv_px, xmin, ymin, xmax, ymax, bmp_w, bmp_h, sdf_u8.tobytes()


def patch_phxfd_blob(
    phxfd_bytes: bytes,
    tt: TTFont,
    extra_chars: str = SK_CZ_CHARS,
) -> Tuple[bytes, int, int]:
    """
    Pridá chýbajúce SK + CZ znaky do Slotu 0 PHXFD/GFOF atlasu (zoradí podľa (-bmp_h, -cp))
    a odstráni ich duplikáty zo zvyšných fallback slotov (napr. ALL-CAPS AgencyGothicCT).

    Vracia (patched_phxfd_bytes, added_count, removed_fallback_dups).
    """
    gi = phxfd_bytes.find(b"GFOF")
    if gi == -1:
        raise ValueError("V PHXFD súbore sa nenašla hlavička GFOF.")

    pre = bytearray(phxfd_bytes[:gi])
    g = phxfd_bytes[gi:]
    old_gfof_len = len(g)
    old_leb = encode_uleb128(old_gfof_len)

    # Nájdenie všetkých 3 výskytov dĺžky GFOF v pre-GFOF hlavičke
    leb_offs: List[int] = []
    pos_search = 0
    while True:
        k = pre.find(old_leb, pos_search)
        if k == -1:
            break
        leb_offs.append(k)
        pos_search = k + len(old_leb)
    if len(leb_offs) != 3:
        raise RuntimeError(
            f"Neočakávaný počet ULEB128 dĺžok v pre-GFOF hlavičke: {len(leb_offs)} (očakávané 3)."
        )

    font_px = float(struct.unpack_from("<I", g, 0x10)[0])
    num_slots = struct.unpack_from("<I", g, 0x20)[0]
    gfof_hdr = g[:0x24]

    # Rozparsovanie všetkých slotov
    slots: List[Tuple[bytearray, List[Tuple[int, float, float, float, float, float, int, int, bytes]]]] = []
    pos = 0x24
    for _ in range(num_slots):
        shdr = bytearray(g[pos : pos + 32])
        nglyphs = struct.unpack_from("<I", shdr, 0)[0]
        pos += 32
        recs: List[Tuple[int, float, float, float, float, float, int, int, bytes]] = []
        for _ in range(nglyphs):
            cp, adv, xmin, ymin, xmax, ymax, aw_f, ah_f, boff = struct.unpack_from("<I7fI", g, pos)
            pos += 36
            aw, ah = int(round(aw_f)), int(round(ah_f))
            blen = aw * ah
            bmp = g[boff : boff + blen] if blen > 0 else b""
            recs.append((cp, adv, xmin, ymin, xmax, ymax, aw, ah, bmp))
        slots.append((shdr, recs))

    # Doplnenie chýbajúcich SK/CZ znakov do Slotu 0
    slot0_shdr, slot0_recs = slots[0]
    existing_s0 = {r[0] for r in slot0_recs}
    added = 0
    seen_req = set()
    for ch in extra_chars:
        cp = ord(ch)
        if cp in seen_req or cp in existing_s0:
            continue
        seen_req.add(cp)
        adv, xmin, ymin, xmax, ymax, aw, ah, bmp = rasterize_glyph_sdf(tt, cp, font_px=font_px)
        slot0_recs.append((cp, adv, xmin, ymin, xmax, ymax, aw, ah, bmp))
        existing_s0.add(cp)
        added += 1

    # Zoradenie Slotu 0 podľa (-bmp_h, -cp), presne ako oficiálny GFOF kompilátor
    slot0_recs.sort(key=lambda r: (-r[7], -r[0]))
    slots[0] = (slot0_shdr, slot0_recs)

    # Odstránenie duplicitných SK/CZ znakov (najmä ALL-CAPS AgencyGothicCT) z fallback slotov 1..N-1
    removed_dups = 0
    for si in range(1, num_slots):
        shdr, recs = slots[si]
        filtered = [r for r in recs if r[0] not in existing_s0]
        removed_dups += len(recs) - len(filtered)
        slots[si] = (shdr, filtered)

    # Zloženie nového GFOF bloku
    tables_end = 0x24 + sum(32 + len(recs) * 36 for _, recs in slots)
    out_tables = bytearray(tables_end)
    out_tables[:0x24] = gfof_hdr
    bmp_chunks: List[bytes] = []
    tbl_pos = 0x24
    bmp_cursor = tables_end

    for shdr, recs in slots:
        struct.pack_into("<I", shdr, 0, len(recs))
        out_tables[tbl_pos : tbl_pos + 32] = shdr
        tbl_pos += 32
        for cp, adv, xmin, ymin, xmax, ymax, aw, ah, bmp in recs:
            struct.pack_into(
                "<I7fI",
                out_tables,
                tbl_pos,
                cp,
                adv,
                xmin,
                ymin,
                xmax,
                ymax,
                float(aw),
                float(ah),
                bmp_cursor,
            )
            tbl_pos += 36
            if bmp:
                bmp_chunks.append(bmp)
                bmp_cursor += len(bmp)

    new_gfof = bytes(out_tables) + b"".join(bmp_chunks)
    new_leb = encode_uleb128(len(new_gfof))
    if len(new_leb) != len(old_leb):
        raise RuntimeError(
            f"Zmenila sa dĺžka ULEB128 poľa pre GFOF ({len(old_leb)} -> {len(new_leb)} B)."
        )

    for lo in leb_offs:
        pre[lo : lo + len(new_leb)] = new_leb

    return bytes(pre) + new_gfof, added, removed_dups


def build_sk_cz_font_assets(
    font_assets: Dict[str, object],
    read_blob_fn,
    progress_cb=None,
) -> Tuple[List[Tuple[int, bytes]], Dict[str, str]]:
    """
    Pripraví 3 upravené fontové assety (pre plnú SK + CZ diakritiku v UI aj titulkoch):
      1. SplinteredLiberty.ttf  (pridaných 18 SK/CZ znakov)
      2. NotoSansCJK-Medium_Primary_Base (PHXFD/GFOF)
      3. NotoSansCJK-Regular_Secondary_Base (PHXFD/GFOF)

    Vracia ([(self_fid, patched_blob), ...], stats_dict).
    """
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    req_names = (
        "BarlowCondensed-Regular",
        "SplinteredLiberty",
        "NotoSansCJK-Medium_Primary_Base",
        "NotoSansCJK-Regular_Secondary_Base",
    )
    missing = [n for n in req_names if n not in font_assets]
    if missing:
        raise RuntimeError(f"V DataPC.forge sa nenašli požadované fonty: {', '.join(missing)}")

    barlow_asset = font_assets["BarlowCondensed-Regular"]
    splint_asset = font_assets["SplinteredLiberty"]
    pri_desc_asset = font_assets["NotoSansCJK-Medium_Primary_Base"]
    sec_desc_asset = font_assets["NotoSansCJK-Regular_Secondary_Base"]

    log("[*] Upravujem herné fonty pre plnú SK + CZ diakritiku (40/40 znakov)...")
    barlow_ttf_raw = read_blob_fn(barlow_asset)
    splint_ttf_raw = read_blob_fn(splint_asset)
    pri_phxfd_raw = read_blob_fn(pri_desc_asset)
    sec_phxfd_raw = read_blob_fn(sec_desc_asset)

    # 1. Doplnenie 18 chýbajúcich SK/CZ glyfov do SplinteredLiberty.ttf
    splint_ttf_patched = patch_splintered_liberty_ttf(splint_ttf_raw)
    tt_splint = TTFont(io.BytesIO(splint_ttf_patched))
    tt_barlow = TTFont(io.BytesIO(barlow_ttf_raw))

    # 2. Doplnenie 18 SK/CZ SDF glyfov do Slotu 0 Primary_Base a Secondary_Base + zmazanie ALL-CAPS duplikátov
    pri_phxfd_patched, pri_added, pri_removed = patch_phxfd_blob(pri_phxfd_raw, tt_splint, SK_CZ_CHARS)
    sec_phxfd_patched, sec_added, sec_removed = patch_phxfd_blob(sec_phxfd_raw, tt_barlow, SK_CZ_CHARS)

    tt_splint.close()
    tt_barlow.close()

    log(
        f"    [OK] SplinteredLiberty.ttf     : {len(splint_ttf_raw):,} -> {len(splint_ttf_patched):,} B (+18 SK/CZ glyfov)"
    )
    log(
        f"    [OK] Primary_Base PHXFD/GFOF   : {len(pri_phxfd_raw):,} -> {len(pri_phxfd_patched):,} B "
        f"(+{pri_added} do Slotu 0, -{pri_removed} ALL-CAPS duplikátov)"
    )
    log(
        f"    [OK] Secondary_Base PHXFD/GFOF : {len(sec_phxfd_raw):,} -> {len(sec_phxfd_patched):,} B "
        f"(+{sec_added} do Slotu 0, -{sec_removed} ALL-CAPS duplikátov)"
    )

    extra_assets: List[Tuple[int, bytes]] = [
        (splint_asset.self_fid, splint_ttf_patched),
        (pri_desc_asset.self_fid, pri_phxfd_patched),
        (sec_desc_asset.self_fid, sec_phxfd_patched),
    ]
    stats = {
        "splint_size": f"{len(splint_ttf_patched):,}",
        "pri_added": str(pri_added),
        "pri_removed": str(pri_removed),
        "sec_added": str(sec_added),
        "sec_removed": str(sec_removed),
    }
    return extra_assets, stats
