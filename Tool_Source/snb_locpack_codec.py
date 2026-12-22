"""
Skull and Bones — Anvil LocalizationPackage (Re-Pair Grammar Codec) Decoder & Encoder.

Umožňuje 100 % bezstratové dekódovanie a opätovné zakódovanie binárnych tabuliek reťazcov
s plnou podporou slovenskej/českej diakritiky (Unicode BMP), kontrolou 16-bitových offsetov
pod-reťazcov a adaptívnou kompresiou do presnej pôvodnej veľkosti súboru (target_size).
"""

from __future__ import annotations

import struct
import unicodedata
from typing import Dict, List, Optional, Tuple

import numpy as np


class SizeBudgetError(RuntimeError):
    """Vyhodené, keď zakódovaný balík nevojde do povolenej veľkosti alebo 16-bit limitu banky."""


def strip_sk_diacritics(text: str) -> str:
    """Voliteľné odstránenie diakritiky (ak by ju niektorý herný font nezobrazoval)."""
    nfkd = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def decode_localization_package(blob: bytes) -> List[Tuple[int, List[Tuple[int, str]]]]:
    """
    Dekóduje Anvil LocalizationPackage so zachovaním presného poradia (sid, [(sub_id, text), ...]).
    """
    esc_word, num_nodes = struct.unpack_from(">HH", blob, 0)
    thresh = esc_word & 0xFF
    sub_off = (thresh << 8) - thresh

    nodes: List[Tuple[int, int]] = [
        struct.unpack_from(">HH", blob, 4 + i * 4) for i in range(num_nodes)
    ]

    # Iteratívna expanzia slovníka v poradí expand(b) + expand(a)
    memo: List[Optional[str]] = [None] * num_nodes
    for root_i in range(num_nodes):
        if memo[root_i] is not None:
            continue
        stack: List[Tuple[int, bool]] = [(root_i, False)]
        while stack:
            idx, visited = stack.pop()
            if memo[idx] is not None:
                continue
            a, b = nodes[idx]
            if b == 0:
                memo[idx] = chr(a)
            elif visited:
                memo[idx] = (memo[b] or "") + (memo[a] or "")
            else:
                stack.append((idx, True))
                if memo[a] is None:
                    stack.append((a, False))
                if memo[b] is None:
                    stack.append((b, False))

    def decode_slice(raw: bytes) -> str:
        out: List[str] = []
        p = 0
        n = len(raw)
        while p < n:
            b = raw[p]
            p += 1
            if b < thresh:
                idx = b + 1
            elif b == 0xFF:
                idx = ((raw[p] << 8) | raw[p + 1]) + 1
                p += 2
            else:
                idx = (((b << 8) | raw[p]) - sub_off) + 1
                p += 1
            out.append(memo[idx] or "")
        return "".join(out)

    pos = 4 + num_nodes * 4
    num_str = struct.unpack_from(">H", blob, pos)[0]
    tbl_off = pos + 2
    blob_len = len(blob)

    records: List[Tuple[int, List[Tuple[int, str]]]] = []
    for i in range(num_str):
        sid, f2, f3 = struct.unpack_from(">QII", blob, tbl_off + i * 16)
        if i + 1 < num_str:
            _, nf2, nf3 = struct.unpack_from(">QII", blob, tbl_off + (i + 1) * 16)
        else:
            nf2, nf3 = blob_len, f2

        r3 = blob[f3:nf3]
        r2 = blob[f2:nf2]
        cnt, first_end = struct.unpack_from(">HH", r3, 0)

        subs: List[Tuple[int, str]] = [(0, decode_slice(r2[:first_end]))]
        if cnt > 0:
            prev = first_end
            for si in range(cnt):
                sub_id, end_o = struct.unpack_from(">HH", r3, 4 + si * 4)
                subs.append((sub_id, decode_slice(r2[prev:end_o])))
                prev = end_o
        records.append((sid, subs))

    return records


def decode_to_dict(blob: bytes) -> Dict[Tuple[int, int], str]:
    out: Dict[Tuple[int, int], str] = {}
    for sid, subs in decode_localization_package(blob):
        for sub_id, txt in subs:
            out[(sid, sub_id)] = txt
    return out


def flatten_records(records: List[Tuple[int, List[Tuple[int, str]]]]) -> List[Tuple[int, str]]:
    """
    Prevedie zoznam bánk (sid, [(sub_id, text), ...]) na plochý zoznam
    [(true_id, text), ...] zoradený podľa true_id = sid + sub_id.
    """
    flat: List[Tuple[int, str]] = []
    for sid, subs in records:
        for sub_id, txt in subs:
            flat.append((sid + sub_id, txt))
    flat.sort(key=lambda item: item[0])
    return flat


def _build_repair_blob(
    records: List[Tuple[int, List[Tuple[int, str]]]],
    max_nodes: int,
    min_freq: int = 15,
) -> Tuple[bytes, int, int, int]:
    """
    Rýchly NumPy multi-merge Re-Pair enkóder s dynamickým delením bánk podľa
    true_id = base_sid + sub_id (rieši 16-bitový limit r2 offsetu 65 535 B).
    Vracia (blob_bytes, num_nodes, thresh, max_bank_r2_bytes).
    """
    # Zoradiť všetky reťazce podľa skutočného 64-bitového ID (true_id = sid + sub_id)
    flat_items = flatten_records(records)

    # Zistenie všetkých unikátnych UTF-16 BMP znakov (len <= 0xFFFF)
    char_set = set()
    for _, txt in flat_items:
        for ch in txt:
            cp = ord(ch)
            if cp > 0xFFFF:
                raise ValueError(f"Nepodporovaný znak mimo UTF-16 BMP: U+{cp:X} ({ch!r})")
            char_set.add(cp)

    all_chars = sorted(char_set)
    char_to_tok = {cp: i + 1 for i, cp in enumerate(all_chars)}
    nodes: List[Tuple[int, int]] = [(0, 0)] + [(cp, 0) for cp in all_chars]

    # Ploché int32 pole oddelené 0 (sentinel medzi každým reťazcom)
    flat: List[int] = []
    for _, txt in flat_items:
        if txt:
            flat.extend(char_to_tok[ord(ch)] for ch in txt)
        flat.append(0)
    arr = np.array(flat, dtype=np.int32)

    # Iteratívne zlučovanie najčastejších disjunktných dvojíc znakov/tokenov
    while len(nodes) < max_nodes and arr.size > 2:
        a = arr[:-1]
        b = arr[1:]
        valid = (a > 0) & (b > 0)
        if not np.any(valid):
            break
        keys = (a[valid].astype(np.int64) << 16) | b[valid].astype(np.int64)
        uniq, counts = np.unique(keys, return_counts=True)
        mask = counts >= min_freq
        uniq, counts = uniq[mask], counts[mask]
        if uniq.size == 0:
            break

        order = np.argsort(-counts)[:300]
        used = set()
        merge_keys: List[int] = []
        merge_ids: List[int] = []
        for idx in order:
            k = int(uniq[idx])
            ta, tb = k >> 16, k & 0xFFFF
            if ta in used or tb in used:
                continue
            if len(nodes) >= max_nodes:
                break
            used.add(ta)
            used.add(tb)
            nid = len(nodes)
            # Dekóder skladá expand(b) + expand(a) => uložíme (tb, ta)
            nodes.append((tb, ta))
            merge_keys.append(k)
            merge_ids.append(nid)

        if not merge_keys:
            break

        all_keys = (arr[:-1].astype(np.int64) << 16) | arr[1:].astype(np.int64)
        mk_arr = np.array(merge_keys, dtype=np.int64)
        mi_arr = np.array(merge_ids, dtype=np.int32)
        s_ord = np.argsort(mk_arr)
        mk_arr = mk_arr[s_ord]
        mi_arr = mi_arr[s_ord]

        pos = np.searchsorted(mk_arr, all_keys)
        pos_clip = np.minimum(pos, mk_arr.size - 1)
        hit = mk_arr[pos_clip] == all_keys

        # Ošetrenie opakovaní rovnakých znakov (napr. 'aaa')
        if hit.size > 1 and np.any(hit[:-1] & hit[1:]):
            hi = np.flatnonzero(hit)
            keep_m = np.ones(hi.size, dtype=bool)
            for j in range(1, hi.size):
                if keep_m[j - 1] and hi[j] == hi[j - 1] + 1:
                    keep_m[j] = False
            hit[:] = False
            hit[hi[keep_m]] = True

        hit_idx = np.flatnonzero(hit)
        if hit_idx.size == 0:
            break
        out_arr = arr.copy()
        out_arr[hit_idx] = mi_arr[pos_clip[hit_idx]]
        keep_mask = np.ones(out_arr.size, dtype=bool)
        keep_mask[hit_idx + 1] = False
        arr = out_arr[keep_mask]

    # Prečíslovanie uzlov 1..N-1 podľa výslednej frekvencie (najčastejšie -> 1-bajtové kódy)
    nz = arr[arr > 0]
    freq = np.bincount(nz, minlength=len(nodes))
    order_nodes = sorted(range(1, len(nodes)), key=lambda i: int(freq[i]), reverse=True)
    old_to_new = np.zeros(len(nodes), dtype=np.int32)
    for new_i, old_i in enumerate(order_nodes, 1):
        old_to_new[old_i] = new_i

    new_nodes: List[Tuple[int, int]] = [(0, 0)]
    for old_i in order_nodes:
        ta, tb = nodes[old_i]
        if tb == 0:
            new_nodes.append((ta, 0))
        else:
            new_nodes.append((int(old_to_new[ta]), int(old_to_new[tb])))

    n_nodes = len(new_nodes)
    thresh = 0xFE
    while thresh > 0xE0 and (thresh + (0xFF - thresh) * 256) < n_nodes:
        thresh -= 1
    sub_off = (thresh << 8) - thresh
    two_byte_limit = thresh + (0xFF - thresh) * 256

    # Rýchla kódovacia tabuľka bajtových sekvencií pre každý nový index 1..n_nodes-1
    tok_bytes: List[bytes] = [b""] * n_nodes
    for idx in range(1, n_nodes):
        v = idx - 1
        if v < thresh:
            tok_bytes[idx] = bytes((v,))
        elif v < two_byte_limit:
            enc16 = v + sub_off
            tok_bytes[idx] = bytes(((enc16 >> 8) & 0xFF, enc16 & 0xFF))
        else:
            tok_bytes[idx] = bytes((0xFF, (v >> 8) & 0xFF, v & 0xFF))

    # Rozdelenie plochého poľa späť na jednotlivé reťazce a dynamické delenie do bánk
    zero_positions = np.flatnonzero(arr == 0)
    mapped_all = old_to_new[arr].tolist()

    banks: List[Tuple[int, bytes, List[Tuple[int, int]]]] = []
    max_bank_r2 = 0
    start_p = 0
    cur_base: Optional[int] = None
    cur_r2 = bytearray()
    cur_ends: List[Tuple[int, int]] = []

    for z_i, (tid, _) in enumerate(flat_items):
        end_p = int(zero_positions[z_i])
        sbytes = b"".join(tok_bytes[tok] for tok in mapped_all[start_p:end_p])
        start_p = end_p + 1
        if len(sbytes) > 0xFFFF:
            raise SizeBudgetError(
                f"Jediný reťazec (id=0x{tid:x}) presiahol 16-bitový limit 65 535 B ({len(sbytes):,} B)."
            )

        if (
            cur_base is None
            or (tid - cur_base) > 0xFFFF
            or (len(cur_r2) + len(sbytes)) > 0xFFFF
            or len(cur_ends) >= 0xFFFF
        ):
            if cur_base is not None:
                if len(cur_r2) > max_bank_r2:
                    max_bank_r2 = len(cur_r2)
                banks.append((cur_base, bytes(cur_r2), cur_ends))
            cur_base = tid
            cur_r2 = bytearray(sbytes)
            cur_ends = [(0, len(cur_r2))]
        else:
            cur_r2.extend(sbytes)
            cur_ends.append((tid - cur_base, len(cur_r2)))

    if cur_base is not None:
        if len(cur_r2) > max_bank_r2:
            max_bank_r2 = len(cur_r2)
        banks.append((cur_base, bytes(cur_r2), cur_ends))

    num_str = len(banks)
    if num_str > 0xFFFF:
        raise SizeBudgetError(
            f"Počet dynamických bánk ({num_str:,}) presiahol 16-bitový limit 65 535."
        )

    r3_chunks: List[bytes] = []
    r2_chunks: List[bytes] = []
    tbl_entries: List[Tuple[int, int, int]] = []  # (sid, r2_rel, r3_rel)

    r3_cursor = 0
    r2_cursor = 0
    for b_sid, b_r2, end_offsets in banks:
        cnt = len(end_offsets) - 1
        first_end = end_offsets[0][1]
        r3_buf = bytearray(4 + cnt * 4)
        struct.pack_into(">HH", r3_buf, 0, cnt, first_end & 0xFFFF)
        for si in range(cnt):
            s_id, e_off = end_offsets[si + 1]
            struct.pack_into(">HH", r3_buf, 4 + si * 4, s_id & 0xFFFF, e_off & 0xFFFF)

        tbl_entries.append((b_sid, r2_cursor, r3_cursor))
        r3_chunks.append(bytes(r3_buf))
        r2_chunks.append(b_r2)
        r3_cursor += len(r3_buf)
        r2_cursor += len(b_r2)

    # Zloženie finálneho binárneho balíka (bez koncových padding bajtov)
    r3_base = 4 + n_nodes * 4 + 2 + num_str * 16
    r2_base = r3_base + r3_cursor

    out = bytearray(r2_base + r2_cursor)
    struct.pack_into(">HH", out, 0, thresh, n_nodes)
    for i, (ta, tb) in enumerate(new_nodes):
        struct.pack_into(">HH", out, 4 + i * 4, ta, tb)
    struct.pack_into(">H", out, 4 + n_nodes * 4, num_str)

    tbl_off = 4 + n_nodes * 4 + 2
    for i, (sid, r2_rel, r3_rel) in enumerate(tbl_entries):
        struct.pack_into(">QII", out, tbl_off + i * 16, sid, r2_base + r2_rel, r3_base + r3_rel)

    p3 = r3_base
    for ch in r3_chunks:
        out[p3 : p3 + len(ch)] = ch
        p3 += len(ch)

    p2 = r2_base
    for ch in r2_chunks:
        out[p2 : p2 + len(ch)] = ch
        p2 += len(ch)

    return bytes(out), n_nodes, thresh, max_bank_r2


def encode_localization_package(
    records: List[Tuple[int, List[Tuple[int, str]]]],
    target_size: Optional[int] = None,
    strip_diacritics: bool = False,
    verify: bool = True,
) -> Tuple[bytes, Dict[str, int]]:
    """
    Zakóduje LocalizationPackage pomocou dynamického delenia bánk a adaptívnej Re-Pair
    kompresie tak, aby:
      1. Každá banka sid mala r2 dĺžku <= 65 535 B (limit 16-bit offsetov).
      2. Pri target_size=None (autentický CAS režim) vrátil nepadovaný blob (trailing_bytes=0).
      3. Pri zadanom target_size nepresiahol limit a doplnil nuly na presnú veľkosť.
      4. Povinným spätným dekódovaním sa overila 100 % bezstratová zhoda podľa true_id = sid + sub_id.
    """
    if strip_diacritics:
        work_recs = [
            (sid, [(sub_id, strip_sk_diacritics(txt)) for sub_id, txt in subs])
            for sid, subs in records
        ]
    else:
        work_recs = records

    attempts = [(2400, 15), (4200, 10), (5600, 8), (7200, 6)]
    last_blob = b""
    last_nodes = 0
    last_thresh = 0
    last_max_bank = 0

    for max_nodes, min_freq in attempts:
        blob, n_nodes, thresh, max_bank = _build_repair_blob(work_recs, max_nodes=max_nodes, min_freq=min_freq)
        last_blob, last_nodes, last_thresh, last_max_bank = blob, n_nodes, thresh, max_bank

        fits_bank = max_bank <= 65535
        fits_size = target_size is None or len(blob) <= target_size
        if fits_bank and fits_size:
            raw_size = len(blob)
            if target_size is not None and raw_size < target_size:
                blob = blob + b"\x00" * (target_size - raw_size)
            if verify:
                decoded = decode_localization_package(blob)
                if flatten_records(decoded) != flatten_records(work_recs):
                    raise RuntimeError("Re-Pair round-trip self-check zlyhal (nezhoda reťazcov podľa true_id)!")
                num_banks = len(decoded)
            else:
                num_banks = struct.unpack_from(">H", blob, 4 + n_nodes * 4)[0]
            return blob, {
                "raw_size": raw_size,
                "final_size": len(blob),
                "nodes": n_nodes,
                "banks": num_banks,
                "thresh": thresh,
                "max_bank_bytes": max_bank,
            }

    if last_max_bank > 65535:
        raise SizeBudgetError(
            f"Niektorá dialógová banka presiahla 16-bitový limit 65 535 B "
            f"(najväčšia banka: {last_max_bank:,} B aj pri {last_nodes} uzloch). "
            "Skráť najdlhšie preložené vety alebo skús --strip-diacritics."
        )
    overflow = len(last_blob) - (target_size or 0)
    raise SizeBudgetError(
        f"Zakódovaný balík presiahol povolenú veľkosť {target_size:,} B o {overflow:+,} B "
        f"(aj pri {last_nodes} uzloch Re-Pair). Skús --strip-diacritics alebo skrátiť dlhšie popisy."
    )
