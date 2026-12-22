"""
Skull and Bones — Anvil Forge (.forge / IomZip v1 + scimitar v29) Reader & Micropatch Writer.

Vlastnosti:
  - Automatické vyhľadanie priečinka hry na ľubovoľnom disku (registre Ubisoft Connect, disky C..Z).
  - Read-only IomZipReader & ForgeV29Reader s podporou LZ4 (comp=3), Zlib (comp=12) aj surových dát.
  - Dynamické objavenie aktívnych LocalizationPackage tabuliek priamo z DataPC.forge
    (ClassID = 0x6e3c9c6f) — žiadne napevno zakódované file_id ani čísla patchov!
  - Presný zapisovač scimitar v29 (.forge) a IomZip v1 (LZ4, 512 B sektorové zarovnanie, pätička).
  - Podpora pre minimálny mikropatch (DataPC_asset_patch_<N+1>.forge) aj in-place režim so zálohou.
"""

from __future__ import annotations

import glob
import json
import os
import re
import shutil
import struct
import winreg
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

import lz4.block
import xxhash


IOMZIP_MAGIC = b"IomZip\x00"
SCIMITAR_MAGIC = b"scimitar\x00"
LOCPACK_CLASS_ID = 0x6E3C9C6F
PHOENIX_FONT_CLASS_ID = 0xA6EA7232
PHOENIX_FONTDESC_CLASS_ID = 0xCBD4939A
PAGE_SIZE = 0x10000          # 64 KiB
SUPERCHUNK_PAGES = 1024      # 64 MiB virtuálny rozsah jedného super-chunku
SECTOR_ALIGN = 0x200         # 512 B zarovnanie stránok v IomZip
FORGE_HEADER_SIZE = 0x41A    # scimitar v29
FAT_OFFSET = 0x41A
SUBTABLE_OFFSET = 0x446
INDEX_OFFSET = 0x476
NAME_RECORD_SIZE = 0xC0      # 192 B
PREFETCH_FID = 0x91
PREFETCH_UID = 0xC131BBB210BE0263
GLOBAL_META_FID = 0x10
FLEGO_MICROPATCH_UID = 0x464C45474F534E42  # b"FLEGOSNB"
BACKUP_DIR_NAME = "_FLEGO_BACKUP"
STATE_FILE_NAME = "flego_state.json"
ANVIL_FRAME_MAGIC = bytes.fromhex("33aafb5799fa0410")
DESC_OUTER_TAG = bytes.fromhex("3f5080aeea0805f3")
DESC_PROP_TAG = bytes.fromhex("b58983d2")
_INI_ASSET_PATCH_RE = re.compile(
    r"^(\s*Data<Platform>_asset_patch_(\d+)\.forge\s*=\s*\S+\s*)$",
    re.IGNORECASE,
)


def compute_asset_fid(blob: bytes) -> int:
    """Vypočíta autentický Anvil CAS file_id = xxHash64(blob, seed=0)."""
    return xxhash.xxh64(blob, seed=0).intdigest()


def anvil_adler32_zero(data: bytes) -> int:
    """Adler-32 kontrolný súčet s počiatočným stavom s1=0, s2=0 (formát Anvil rámcov v DataPC.forge)."""
    std = zlib.adler32(data)
    s1 = ((std & 0xFFFF) - 1) % 65521
    s2 = (((std >> 16) & 0xFFFF) - len(data)) % 65521
    return (s2 << 16) | s1


def _get_backup_dir(game_dir: str) -> str:
    return os.path.join(game_dir, BACKUP_DIR_NAME)


def _get_state_path(game_dir: str) -> str:
    return os.path.join(_get_backup_dir(game_dir), STATE_FILE_NAME)


def load_flego_state(game_dir: str) -> Dict:
    p = _get_state_path(game_dir)
    if not os.path.isfile(p):
        return {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_flego_state(game_dir: str, state: Dict) -> None:
    bdir = _get_backup_dir(game_dir)
    os.makedirs(bdir, exist_ok=True)
    p = _get_state_path(game_dir)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, p)


def _collect_flego_fids(game_dir: str) -> Set[int]:
    fids: Set[int] = set()
    for mp in find_flego_micropatches(game_dir):
        try:
            with IomZipReader(mp) as r:
                for e in ForgeV29Reader(r).list_entries():
                    if e.file_id not in (GLOBAL_META_FID, PREFETCH_FID):
                        fids.add(e.file_id)
        except Exception:
            pass
    state = load_flego_state(game_dir)
    for item in state.get("patched_fids", []):
        try:
            fids.add(int(item, 16) if isinstance(item, str) else int(item))
        except (TypeError, ValueError):
            pass
    return fids


_UI_FONT_TARGETS: Set[Tuple[str, int]] = {
    ("BarlowCondensed-Regular", PHOENIX_FONT_CLASS_ID),
    ("SplinteredLiberty", PHOENIX_FONT_CLASS_ID),
    ("NotoSansCJK-Medium_Primary_Base", PHOENIX_FONTDESC_CLASS_ID),
    ("NotoSansCJK-Regular_Secondary_Base", PHOENIX_FONTDESC_CLASS_ID),
}


def _parse_hex_or_int_fids(items) -> Set[int]:
    out: Set[int] = set()
    for item in items or []:
        try:
            out.add(int(item, 16) if isinstance(item, str) else int(item))
        except (TypeError, ValueError):
            pass
    return out


def _is_single_forge_flego_patched(game_dir: str, forge_path: str, flego_fids: Set[int]) -> bool:
    if not os.path.isfile(forge_path) or not flego_fids:
        return False
    try:
        state = load_flego_state(game_dir)
        candidate_self_fids = _parse_hex_or_int_fids(state.get("patched_self_fids", []))
        candidate_self_fids.update(_parse_hex_or_int_fids(state.get("patched_font_self_fids", [])))
        if candidate_self_fids:
            with IomZipReader(forge_path) as r:
                for e in ForgeV29Reader(r).list_entries():
                    if e.file_id in candidate_self_fids:
                        raw = r.read_at(e.offset, e.size)
                        if len(raw) >= 82 and raw[:8] == ANVIL_FRAME_MAGIC:
                            _, c1 = struct.unpack_from("<II", raw, 19)
                            pay2 = raw[31 + c1 + 31 :]
                            io_pos = pay2.find(DESC_OUTER_TAG)
                            if io_pos != -1 and io_pos + 48 <= len(pay2):
                                tfid, _ = struct.unpack_from("<QI", pay2, io_pos + 36)
                                if tfid in flego_fids:
                                    return True

        font_descs = _extract_ui_font_descriptors(forge_path, _UI_FONT_TARGETS)
        if any(tfid in flego_fids for _, _, tfid, _ in font_descs.values()):
            return True

        descs = _scan_datapc_descriptors(forge_path)
        if any(t_fid in flego_fids for _, _, _, t_fid, _, _ in descs):
            return True
    except Exception:
        return False
    return False


def is_datapc_flego_patched(game_dir: str, datapc_path: Optional[str] = None) -> bool:
    """
    Zistí, či živý DataPC.forge (alebo DataPC_extra.forge) aktuálne odkazuje na niektorý
    z Flego mikropatch assetov (LocalizationPackage alebo upravené fonty/SDF atlasy).
    Ak Ubisoft aktualizoval hru, nové oficiálne file_id sa nezhodujú -> vráti False.
    """
    flego_fids = _collect_flego_fids(game_dir)
    if not flego_fids:
        return False
    if datapc_path is not None:
        return _is_single_forge_flego_patched(game_dir, datapc_path, flego_fids)

    dp_live = os.path.join(game_dir, "DataPC.forge")
    extra_live = os.path.join(game_dir, "DataPC_extra.forge")
    if _is_single_forge_flego_patched(game_dir, dp_live, flego_fids):
        return True
    if os.path.isfile(extra_live) and _is_single_forge_flego_patched(game_dir, extra_live, flego_fids):
        return True
    return False


def _strip_ini_patch_lines(text: str, remove_above: Optional[int] = None, remove_nums: Optional[Set[int]] = None) -> str:
    lines = text.splitlines(keepends=True)
    out: List[str] = []
    for ln in lines:
        stripped = ln.rstrip("\r\n")
        m = _INI_ASSET_PATCH_RE.match(stripped)
        if m:
            pno = int(m.group(2))
            if remove_above is not None and pno > remove_above:
                continue
            if remove_nums is not None and pno in remove_nums:
                continue
        out.append(ln)
    return "".join(out)


def _get_max_official_patch_num(game_dir: str) -> int:
    patches = [
        p
        for p in glob.glob(os.path.join(game_dir, "DataPC_asset_patch_*.forge"))
        if not is_flego_micropatch(p)
    ]
    return max((patch_sort_key(p)[0] for p in patches), default=0)


def ensure_clean_official_backups(game_dir: str) -> Tuple[str, str, Optional[str]]:
    """
    Udržiava čistú oficiálnu zálohu DataPC.forge.bak, DataPC_extra.forge.bak a streaminginstall.ini.bak
    v priečinku _FLEGO_BACKUP\\. Každý archív kontroluje nezávisle; pri novom oficiálnom update hry
    zálohu bezpečne obnoví.
    """
    bdir = _get_backup_dir(game_dir)
    os.makedirs(bdir, exist_ok=True)
    datapc_live = os.path.join(game_dir, "DataPC.forge")
    extra_live = os.path.join(game_dir, "DataPC_extra.forge")
    ini_live = os.path.join(game_dir, "streaminginstall.ini")
    datapc_bak = os.path.join(bdir, "DataPC.forge.bak")
    extra_bak_path = os.path.join(bdir, "DataPC_extra.forge.bak")
    ini_bak = os.path.join(bdir, "streaminginstall.ini.bak")

    live_patched = is_datapc_flego_patched(game_dir, datapc_live)
    if not live_patched or not os.path.isfile(datapc_bak):
        shutil.copy2(datapc_live, datapc_bak)
        if os.path.isfile(ini_live):
            max_off = _get_max_official_patch_num(game_dir)
            with open(ini_live, "r", encoding="utf-8", newline="") as f:
                raw_ini = f.read()
            cleaned = _strip_ini_patch_lines(raw_ini, remove_above=max_off if max_off > 0 else None)
            with open(ini_bak, "w", encoding="utf-8", newline="") as f:
                f.write(cleaned)
    elif os.path.isfile(ini_live) and not os.path.isfile(ini_bak):
        max_off = _get_max_official_patch_num(game_dir)
        with open(ini_live, "r", encoding="utf-8", newline="") as f:
            raw_ini = f.read()
        cleaned = _strip_ini_patch_lines(raw_ini, remove_above=max_off if max_off > 0 else None)
        with open(ini_bak, "w", encoding="utf-8", newline="") as f:
            f.write(cleaned)

    extra_bak: Optional[str] = None
    if os.path.isfile(extra_live):
        extra_patched = is_datapc_flego_patched(game_dir, extra_live)
        if not extra_patched or not os.path.isfile(extra_bak_path):
            shutil.copy2(extra_live, extra_bak_path)
        extra_bak = extra_bak_path

    return datapc_bak, ini_bak, extra_bak


def is_flego_micropatch(forge_path: str) -> bool:
    """Overí, či ide o mikropatch vytvorený týmto nástrojom (bez rizika pre oficiálne patche)."""
    try:
        with IomZipReader(forge_path) as r:
            ents = ForgeV29Reader(r).list_entries()
            return len(ents) >= 2 and ents[0].file_id == GLOBAL_META_FID and ents[0].uid == FLEGO_MICROPATCH_UID
    except Exception:
        return False


def find_flego_micropatches(game_dir: str) -> List[str]:
    """Vráti zoznam všetkých nainštalovaných Flego mikropatchov v priečinku hry."""
    paths = sorted(
        glob.glob(os.path.join(game_dir, "DataPC_asset_patch_*.forge")),
        key=patch_sort_key,
    )
    return [p for p in paths if is_flego_micropatch(p)]


def _align_up(val: int, align: int) -> int:
    rem = val % align
    return val if rem == 0 else val + (align - rem)


def patch_sort_key(path: str) -> Tuple[int, str]:
    m = re.search(r"_patch_(\d+)\.forge$", path, re.IGNORECASE)
    return (int(m.group(1)) if m else -1, path)


def find_game_dir(explicit_dir: Optional[str] = None) -> Optional[str]:
    """Automaticky vyhľadá inštaláciu Skull and Bones na ľubovoľnom disku."""
    candidates: List[str] = []
    if explicit_dir:
        candidates.append(explicit_dir)

    candidates.extend(
        [
            r"H:\Skull and Bones",
            r"C:\Program Files (x86)\Ubisoft\Ubisoft Game Launcher\games\Skull and Bones",
            r"C:\Program Files\Ubisoft\Ubisoft Game Launcher\games\Skull and Bones",
        ]
    )

    for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (
            r"SOFTWARE\WOW6432Node\Ubisoft\Launcher\Installs",
            r"SOFTWARE\Ubisoft\Launcher\Installs",
        ):
            try:
                with winreg.OpenKey(root, sub) as k:
                    i = 0
                    while True:
                        try:
                            sub_name = winreg.EnumKey(k, i)
                            i += 1
                            with winreg.OpenKey(k, sub_name) as sk:
                                val, _ = winreg.QueryValueEx(sk, "InstallDir")
                                if val and "skull" in val.lower():
                                    candidates.append(val.rstrip("\\/"))
                        except OSError:
                            break
            except OSError:
                pass

    for letter in "DEFGHIJKLMNOPQRSTUVWXYZC":
        drive = f"{letter}:\\"
        if not os.path.exists(drive):
            continue
        for rel in (
            "Skull and Bones",
            r"Games\Skull and Bones",
            r"Ubisoft\Skull and Bones",
            r"Ubisoft Game Launcher\games\Skull and Bones",
            r"SteamLibrary\steamapps\common\Skull and Bones",
            r"Steam\steamapps\common\Skull and Bones",
        ):
            candidates.append(os.path.join(drive, rel))

    seen = set()
    for c in candidates:
        norm = os.path.normpath(c)
        if norm.lower() in seen:
            continue
        seen.add(norm.lower())
        if os.path.isdir(norm) and os.path.isfile(os.path.join(norm, "DataPC.forge")):
            return norm
    return None


class IomZipReader:
    """Virtuálny read-only stream nad IomZip (.forge) alebo surovým scimitar archívom."""

    def __init__(self, path: str, cache_pages: int = 256) -> None:
        self.path = path
        self.f = open(path, "rb")
        self._cache_limit = cache_pages
        self._page_cache: OrderedDict[int, bytes] = OrderedDict()
        self._super_tables: Dict[int, bytes] = {}

        head = self.f.read(0x2017)
        if head[:7] == IOMZIP_MAGIC:
            self.raw_mode = False
            self.v1, self.comp_type, self.v2, self.size = struct.unpack_from("<HIHQ", head, 7)
            self.super_offs = [
                off
                for i in range(1024)
                if (off := struct.unpack_from("<Q", head, 23 + i * 8)[0]) != 0xFFFFFFFFFFFFFFFF
            ]
        elif head[:9] == SCIMITAR_MAGIC:
            self.raw_mode = True
            self.comp_type = 0
            self.f.seek(0, os.SEEK_END)
            self.size = self.f.tell()
            self.super_offs = []
        else:
            self.f.close()
            raise ValueError(f"Neznáma hlavička súboru {path}: {head[:16]!r}")

    def close(self) -> None:
        if self.f and not self.f.closed:
            self.f.close()

    def __enter__(self) -> "IomZipReader":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def _get_page(self, page_idx: int) -> bytes:
        cached = self._page_cache.get(page_idx)
        if cached is not None:
            self._page_cache.move_to_end(page_idx)
            return cached

        si, pi = divmod(page_idx, SUPERCHUNK_PAGES)
        so = self.super_offs[si]
        tbl = self._super_tables.get(si)
        if tbl is None:
            self.f.seek(so)
            tbl = self.f.read(0x2000)
            self._super_tables[si] = tbl

        rel, csz = struct.unpack_from("<II", tbl, pi * 8)
        expected = min(PAGE_SIZE, self.size - page_idx * PAGE_SIZE)
        self.f.seek(so + rel)
        raw = self.f.read(csz)

        if csz == expected:
            dec = raw
        elif self.comp_type == 12:
            dec = zlib.decompress(raw)
        elif self.comp_type == 3:
            dec = lz4.block.decompress(raw, uncompressed_size=expected)
        else:
            raise ValueError(f"Nepodporovaný typ kompresie IomZip: {self.comp_type}")

        self._page_cache[page_idx] = dec
        if len(self._page_cache) > self._cache_limit:
            self._page_cache.popitem(last=False)
        return dec

    def read_at(self, offset: int, length: int) -> bytes:
        if length <= 0 or offset >= self.size:
            return b""
        if self.raw_mode:
            self.f.seek(offset)
            return self.f.read(min(length, self.size - offset))

        out = bytearray()
        end = min(self.size, offset + length)
        cur = offset
        while cur < end:
            p, po = divmod(cur, PAGE_SIZE)
            page = self._get_page(p)
            take = min(len(page) - po, end - cur)
            out.extend(page[po : po + take])
            cur += take
        return bytes(out)


@dataclass
class ForgeEntry:
    index: int
    file_id: int
    uid: int
    name: str
    offset: int
    size: int


class ForgeV29Reader:
    """Čítač vnútornej tabuľky záznamov (scimitar v29), vrátane GlobalMetaFile a NameTable."""

    def __init__(self, stream: IomZipReader) -> None:
        self.stream = stream
        hdr = stream.read_at(0, 64)
        if hdr[:9] != SCIMITAR_MAGIC:
            raise ValueError(f"Neočakávaná vnútorná hlavička .forge: {hdr[:16]!r}")
        self.version = struct.unpack_from("<I", hdr, 9)[0]
        self.fat_off = struct.unpack_from("<Q", hdr, 0x0D)[0]

    def list_entries(self) -> List[ForgeEntry]:
        fh = self.stream.read_at(self.fat_off, 0x40)
        if len(fh) < 0x2C:
            return []
        sub_off = struct.unpack_from("<Q", fh, 0x24)[0]
        entries: List[ForgeEntry] = []
        visited = set()

        while sub_off not in (0, 0xFFFFFFFFFFFFFFFF) and sub_off not in visited:
            visited.add(sub_off)
            sh = self.stream.read_at(sub_off, 0x30)
            if len(sh) < 0x30:
                break
            cnt, _, idx_off, next_sub, _, _, name_off, _ = struct.unpack("<IIQqIIqq", sh)
            if cnt > 0:
                ib = self.stream.read_at(idx_off, cnt * 20)
                nb = self.stream.read_at(name_off, cnt * NAME_RECORD_SIZE) if name_off > 0 else b""
                for i in range(cnt):
                    doff, fid, isz = struct.unpack_from("<QQI", ib, i * 20)
                    uid = 0
                    nm = ""
                    if nb and (i + 1) * NAME_RECORD_SIZE <= len(nb):
                        nbase = i * NAME_RECORD_SIZE
                        uid = struct.unpack_from("<Q", nb, nbase + 4)[0]
                        nm = nb[nbase + 0x2C : nbase + 0xAC].split(b"\x00", 1)[0].decode("latin1", "replace")
                    entries.append(
                        ForgeEntry(index=i, file_id=fid, uid=uid, name=nm, offset=doff, size=isz)
                    )
            if next_sub <= 0:
                break
            sub_off = next_sub
        return entries

    def read_entry_bytes(self, entry: ForgeEntry) -> bytes:
        return self.stream.read_at(entry.offset, entry.size)


@dataclass
class ActiveLocPack:
    name: str
    lang_id: int
    sub_idx: int
    file_id: int
    target_size: int
    self_fid: int
    forge_path: str
    forge_name: str
    data_offset: int
    uid: int

    @property
    def lang_code(self) -> str:
        low = self.name.lower()
        if "english(censored)" in low:
            return "en-censored"
        if "english" in low:
            return "en"
        if "french" in low:
            return "fr"
        if "italian" in low:
            return "it"
        if "german" in low:
            return "de"
        if "spanish(latam)" in low or "spanish(mx)" in low or "mexican" in low:
            return "es-mx"
        if "spanish" in low:
            return "es"
        if "portuguese" in low or "brazil" in low:
            return "pt"
        if "polish" in low:
            return "pl"
        if "russian" in low:
            return "ru"
        if "japanese" in low:
            return "ja"
        if "korean" in low:
            return "ko"
        if "traditional" in low or "cht" in low or "zh-tw" in low:
            return "zh-tw"
        if "simplified" in low or "chs" in low or "chinese" in low:
            return "zh-cn"
        if "arabic" in low:
            return "ar"
        if "dutch" in low:
            return "nl"
        if "czech" in low:
            return "cs"
        return f"id{self.lang_id}"


def _scan_datapc_descriptors(datapc_path: str) -> List[Tuple[int, int, str, int, int, int]]:
    """
    Vyhľadá všetky platné LocalizationPackage deskriptory (ClassID 0x6e3c9c6f) v DataPC.forge.
    Vracia zoznam (lang_id, sub_idx, name, target_fid, target_sz, self_fid).
    """
    pat_cls = struct.pack("<I", LOCPACK_CLASS_ID)
    found: Dict[Tuple[int, int, int], Tuple[int, int, str, int, int, int]] = {}

    def _scan_buf(buf: bytes) -> None:
        pos = 0
        while True:
            idx = buf.find(pat_cls, pos)
            if idx == -1:
                break
            if idx >= 21 and idx + 12 <= len(buf):
                t_fid, t_sz, flg, self_fid, cls_id, sub_idx, lang_id = struct.unpack_from(
                    "<QIBQIII", buf, idx - 21
                )
                if flg == 1 and cls_id == LOCPACK_CLASS_ID and sub_idx in (0, 1) and lang_id < 200:
                    win = buf[max(0, idx - 128) : idx]
                    nm_i = win.find(b"LocalizationPackage")
                    if nm_i != -1:
                        nm = win[nm_i:].split(b"\x00", 1)[0].decode("latin1", "replace")
                        if re.fullmatch(r"LocalizationPackage_[A-Za-z0-9_()\-]+", nm):
                            found[(lang_id, sub_idx, t_fid)] = (lang_id, sub_idx, nm, t_fid, t_sz, self_fid)
            pos = idx + 4

    with IomZipReader(datapc_path) as r:
        # Rýchle okno okolo známej oblasti (ak existuje), inak celý stream
        if r.size > 0x0F700000:
            _scan_buf(r.read_at(0x0F600000, 0x200000))
        if len(found) < 20:
            chunk_sz = 16 * 1024 * 1024
            off = 0
            while off < r.size:
                _scan_buf(r.read_at(off, min(chunk_sz, r.size - off)))
                off += chunk_sz - 256

    return sorted(found.values(), key=lambda x: (x[0], x[1]))


def discover_active_locpacks(
    game_dir: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Tuple[List[ActiveLocPack], int, str]:
    """
    Zistí všetky aktívne LocalizationPackage balíky podľa DataPC.forge a priradí im
    presný zdrojový archív DataPC_asset_patch_*.forge.

    Vracia (list_of_active_locpacks, max_patch_number, latest_patch_path).
    """
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    datapc_live = os.path.join(game_dir, "DataPC.forge")
    if not os.path.isfile(datapc_live):
        raise FileNotFoundError(f"Chýba súbor {datapc_live}")

    datapc_bak = os.path.join(_get_backup_dir(game_dir), "DataPC.forge.bak")
    if is_datapc_flego_patched(game_dir, datapc_live) and os.path.isfile(datapc_bak):
        datapc_path = datapc_bak
        log("Čítam autoritatívnu tabuľku lokalizačných balíkov z čistej zálohy DataPC.forge.bak...")
    else:
        datapc_path = datapc_live
        log("Čítam autoritatívnu tabuľku lokalizačných balíkov z DataPC.forge...")
    descriptors = _scan_datapc_descriptors(datapc_path)

    all_patches = sorted(
        glob.glob(os.path.join(game_dir, "DataPC_asset_patch_*.forge")),
        key=patch_sort_key,
    )
    # Ignorujeme prípadný už nainštalovaný Flego mikropatch, aby sme vždy čítali
    # originálne texty a vypočítali správne číslo nového mikropatchu (oficiálny_max + 1)!
    patches = [p for p in all_patches if not is_flego_micropatch(p)]
    if not patches:
        raise FileNotFoundError(f"V {game_dir} sa nenašli žiadne oficiálne DataPC_asset_patch_*.forge súbory.")

    max_patch_num = max(patch_sort_key(p)[0] for p in patches)
    latest_patch_path = patches[-1]

    # Zmapujeme file_id -> (forge_path, offset, size, uid)
    # Od najnovšieho patchu smerom k starším (ak by rovnaký file_id bol vo viacerých)
    wanted_fids = {d[3] for d in descriptors}
    fid_map: Dict[int, Tuple[str, int, int, int]] = {}

    for p in reversed(patches):
        with IomZipReader(p) as r:
            for e in ForgeV29Reader(r).list_entries():
                if e.file_id in wanted_fids and e.file_id not in fid_map:
                    fid_map[e.file_id] = (p, e.offset, e.size, e.uid)

    # Ak by niečo chýbalo, skúsime aj základný DataPC_asset.forge
    missing = wanted_fids - set(fid_map.keys())
    base_asset = os.path.join(game_dir, "DataPC_asset.forge")
    if missing and os.path.isfile(base_asset):
        with IomZipReader(base_asset) as r:
            for e in ForgeV29Reader(r).list_entries():
                if e.file_id in missing:
                    fid_map[e.file_id] = (base_asset, e.offset, e.size, e.uid)

    active: List[ActiveLocPack] = []
    for lang_id, sub_idx, nm, t_fid, t_sz, self_fid in descriptors:
        loc = fid_map.get(t_fid)
        if loc is None:
            continue
        fp, doff, actual_sz, uid = loc
        if actual_sz != t_sz:
            continue
        active.append(
            ActiveLocPack(
                name=nm,
                lang_id=lang_id,
                sub_idx=sub_idx,
                file_id=t_fid,
                target_size=t_sz,
                self_fid=self_fid,
                forge_path=fp,
                forge_name=os.path.basename(fp),
                data_offset=doff,
                uid=uid,
            )
        )

    return active, max_patch_num, latest_patch_path


def increment_global_meta_file(gmf_bytes: bytes) -> bytes:
    """
    Naklonuje 339-bajtový GlobalMetaFile z najnovšieho oficiálneho patchu
    a korektne nadviaže čísla buildu (vNNN.0.0 + build id + prev_build id).
    """
    if len(gmf_bytes) != 339:
        return gmf_bytes

    b = bytearray(gmf_bytes)
    old_b1 = struct.unpack_from("<I", b, 0x33)[0]
    old_b2 = struct.unpack_from("<I", b, 0x58)[0]
    # Posunieme predchádzajúci build
    struct.pack_into("<I", b, 0x127, old_b1)
    struct.pack_into("<I", b, 0x133, old_b2)
    # Inkrementujeme aktuálny build
    struct.pack_into("<I", b, 0x33, old_b1 + 1)
    struct.pack_into("<I", b, 0x58, old_b2 + 1)

    # Aktualizácia ASCII verzie vNNN.0.0
    m = re.search(rb"v(\d+)\.0\.0", b)
    if m:
        old_ver = m.group(0)
        new_num = int(m.group(1)) + 1
        new_ver = f"v{new_num}.0.0".encode("ascii")
        if len(new_ver) == len(old_ver):
            b[m.start() : m.end()] = new_ver
    return bytes(b)


def build_forge_v29(entries: List[Tuple[int, int, str, bytes]]) -> bytes:
    """
    Zostaví surový scimitar v29 (.forge) obraz zarovnaný na 64 KiB hranicu.
    entries: [(file_id, uid, name, data_bytes), ...]
      - Prvý prvok je GlobalMetaFile (fid=0x10)
      - Posledný prvok je PrefetchingFileInfos (fid=0x91)
    """
    cnt = len(entries)
    capacity = cnt + 8
    name_off = INDEX_OFFSET + capacity * 20
    data_start = name_off + capacity * NAME_RECORD_SIZE + 1

    # Výpočet offsetov dátových blokov
    offsets: List[int] = []
    cur = data_start
    for _, _, _, payload in entries:
        offsets.append(cur)
        cur += len(payload)

    uncomp_size = _align_up(cur, PAGE_SIZE)
    out = bytearray(uncomp_size)

    # 1. Hlavná hlavička scimitar v29
    out[0:9] = SCIMITAR_MAGIC
    struct.pack_into("<IQ", out, 9, 29, FAT_OFFSET)
    struct.pack_into("<Q", out, 0x15, 0x10)
    out[0x1D:0x20] = b"\x01\x01\x00"
    struct.pack_into("<I", out, 0x20, 0x150)

    # 2. FAT hlavička (44 B na 0x41A)
    struct.pack_into("<IIQqiiIQ", out, FAT_OFFSET, cnt, 0, 0, -1, -1, capacity, 1, SUBTABLE_OFFSET)

    # 3. Subtable hlavička (48 B na 0x446)
    struct.pack_into(
        "<IIQqIIQq",
        out,
        SUBTABLE_OFFSET,
        cnt,
        0,
        INDEX_OFFSET,
        -1,
        0,
        capacity - 1,
        name_off,
        -1,
    )

    # 4. Index záznamov (20 B na položku) + NameTable (192 B na položku)
    tail_bytes = struct.pack("<IIIII", 4, 0, 0, 4, 0)
    for i, (fid, uid, nm, payload) in enumerate(entries):
        doff = offsets[i]
        isz = len(payload)
        struct.pack_into("<QQI", out, INDEX_OFFSET + i * 20, doff, fid, isz)

        nbase = name_off + i * NAME_RECORD_SIZE
        struct.pack_into("<IQ", out, nbase, isz, uid)
        nxt = i + 1 if i + 1 < cnt else -1
        prv = i - 1 if i > 0 else -1
        struct.pack_into("<ii", out, nbase + 0x1C, nxt, prv)

        nm_bytes = nm.encode("ascii", "replace")[:0x7F]
        out[nbase + 0x2C : nbase + 0x2C + len(nm_bytes)] = nm_bytes
        out[nbase + 0xAC : nbase + 0xC0] = tail_bytes

        # 5. Kopírovanie samotných dát
        out[doff : doff + isz] = payload

    return bytes(out)


def write_iomzip(out_path: str, raw_forge_bytes: bytes) -> None:
    """
    Zabalí surový scimitar v29 (.forge) do oficiálneho IomZip v1 kontajnera (LZ4, comp=3)
    s 512-bajtovým sektorovým zarovnaním stránok a 15-bajtovou pätičkou.
    """
    tmp_path = out_path + ".tmp"
    total_size = len(raw_forge_bytes)
    num_pages = (total_size + PAGE_SIZE - 1) // PAGE_SIZE
    num_supers = (num_pages + SUPERCHUNK_PAGES - 1) // SUPERCHUNK_PAGES

    super_offs = [0xFFFFFFFFFFFFFFFF] * 1024

    with open(tmp_path, "wb") as f:
        # Miesto pre hlavnú hlavičku (0x2017 B)
        f.write(b"\x00" * 0x2017)

        for si in range(num_supers):
            so = f.tell()
            super_offs[si] = so
            table = bytearray(0x2000)
            f.write(table)

            # Zarovnanie na 512 B pred prvou stránkou super-chunku
            pos = f.tell()
            pad = _align_up(pos, SECTOR_ALIGN) - pos
            if pad:
                f.write(b"\x00" * pad)

            p_start = si * SUPERCHUNK_PAGES
            p_end = min(num_pages, p_start + SUPERCHUNK_PAGES)

            for pi, gpage in enumerate(range(p_start, p_end)):
                chunk_off = gpage * PAGE_SIZE
                page = raw_forge_bytes[chunk_off : chunk_off + PAGE_SIZE]
                comp = lz4.block.compress(page, store_size=False)
                stored = comp if len(comp) < len(page) else page

                cur_pos = f.tell()
                struct.pack_into("<II", table, pi * 8, cur_pos - so, len(stored))
                f.write(stored)

                # Sektorové zarovnanie medzi stránkami (okrem úplne poslednej stránky súboru)
                is_last = gpage == num_pages - 1
                if not is_last:
                    end_pos = f.tell()
                    pad = _align_up(end_pos, SECTOR_ALIGN) - end_pos
                    if pad:
                        f.write(b"\x00" * pad)

            end_super = f.tell()
            f.seek(so)
            f.write(table)
            f.seek(end_super)

        # Pätička IomZip (15 B): magic + uint64(total_file_size)
        eof_pos = f.tell()
        final_file_size = eof_pos + 15
        f.write(IOMZIP_MAGIC)
        f.write(struct.pack("<Q", final_file_size))

        # Zápis finálnej hlavičky
        f.seek(0)
        f.write(IOMZIP_MAGIC)
        f.write(struct.pack("<HIHQ", 1, 3, 1, total_size))
        for off in super_offs:
            f.write(struct.pack("<Q", off))

    os.replace(tmp_path, out_path)


def verify_forge_archive(
    forge_path: str,
    expected_blobs: Dict[int, bytes],
) -> None:
    """
    Povinný self-check vygenerovaného .forge súboru:
    znovu ho otvorí cez IomZipReader + ForgeV29Reader a bit-po-bite porovná vložené balíky.
    """
    with IomZipReader(forge_path) as r:
        v29 = ForgeV29Reader(r)
        ents = v29.list_entries()
        by_fid = {e.file_id: e for e in ents}
        for fid, exp_bytes in expected_blobs.items():
            if fid not in by_fid:
                raise RuntimeError(f"Self-check zlyhal: chýba file_id 0x{fid:016x} v {forge_path}")
            e = by_fid[fid]
            if e.size != len(exp_bytes):
                raise RuntimeError(
                    f"Self-check zlyhal: veľkosť 0x{fid:016x} je {e.size}, očakávaných {len(exp_bytes)}"
                )
            actual = v29.read_entry_bytes(e)
            if actual != exp_bytes:
                raise RuntimeError(f"Self-check zlyhal: obsah 0x{fid:016x} sa nezhoduje!")


def build_micropatch_forge(
    out_path: str,
    latest_patch_path: str,
    modified_assets: List[Tuple[int, int, bytes]],  # (file_id, uid, exact_size_blob)
) -> None:
    """
    Režim A (predvolený): vytvorí minimálny samostatný mikropatch DataPC_asset_patch_<N+1>.forge
    obsahujúci LEN zmenené LocalizationPackage tabuľky + GlobalMetaFile + PrefetchingFileInfos.
    """
    with IomZipReader(latest_patch_path) as r:
        ents = ForgeV29Reader(r).list_entries()
        gmf_entry = ents[0]
        gmf_bytes = increment_global_meta_file(r.read_at(gmf_entry.offset, gmf_entry.size))

    pack_entries: List[Tuple[int, int, str, bytes]] = [
        (GLOBAL_META_FID, FLEGO_MICROPATCH_UID, "GlobalMetaFile", gmf_bytes)
    ]
    expected: Dict[int, bytes] = {}
    for fid, uid, blob in modified_assets:
        pack_entries.append((fid, uid, f"{fid:016x}", blob))
        expected[fid] = blob
    pack_entries.append((PREFETCH_FID, PREFETCH_UID, "PrefetchingFileInfos", b"\x00\x00\x00\x00"))

    raw = build_forge_v29(pack_entries)
    write_iomzip(out_path, raw)
    verify_forge_archive(out_path, expected)


def patch_existing_forge_inplace(
    source_forge_path: str,
    out_path: str,
    modified_assets: List[Tuple[int, int, bytes]],  # (file_id, uid, exact_size_blob)
    create_backup: bool = True,
) -> None:
    """
    Režim B (in-place): zachová všetky existujúce položky zo zdrojového patch_*.forge
    bit-po-bite nezmenené, nahradí zhodné file_id a pridá chýbajúce lokalizačné balíky.
    """
    if create_backup and os.path.abspath(source_forge_path) == os.path.abspath(out_path):
        bak_path = source_forge_path + ".bak"
        if not os.path.isfile(bak_path):
            shutil.copy2(source_forge_path, bak_path)

    mod_map = {fid: (uid, blob) for fid, uid, blob in modified_assets}
    used_fids = set()
    pack_entries: List[Tuple[int, int, str, bytes]] = []
    prefetch_entry: Optional[Tuple[int, int, str, bytes]] = None

    with IomZipReader(source_forge_path) as r:
        v29 = ForgeV29Reader(r)
        for e in v29.list_entries():
            if e.file_id == PREFETCH_FID:
                prefetch_entry = (e.file_id, e.uid, e.name or "PrefetchingFileInfos", v29.read_entry_bytes(e))
                continue
            if e.file_id in mod_map:
                uid, blob = mod_map[e.file_id]
                pack_entries.append((e.file_id, uid or e.uid, e.name or f"{e.file_id:016x}", blob))
                used_fids.add(e.file_id)
            else:
                pack_entries.append((e.file_id, e.uid, e.name or f"{e.file_id:016x}", v29.read_entry_bytes(e)))

    # Pridanie lokalizačných balíkov, ktoré boli v staršom patchi (napr. patch_71 / patch_72)
    for fid, uid, blob in modified_assets:
        if fid not in used_fids:
            pack_entries.append((fid, uid, f"{fid:016x}", blob))

    if prefetch_entry is None:
        prefetch_entry = (PREFETCH_FID, PREFETCH_UID, "PrefetchingFileInfos", b"\x00\x00\x00\x00")
    pack_entries.append(prefetch_entry)

    raw = build_forge_v29(pack_entries)
    write_iomzip(out_path, raw)
    verify_forge_archive(out_path, {fid: blob for fid, _, blob in modified_assets})


@dataclass
class ActiveFontAsset:
    name: str
    class_id: int
    self_fid: int
    target_fid: int
    target_size: int
    forge_path: str
    forge_name: str
    data_offset: int


def _extract_ui_font_descriptors(
    forge_path: str,
    wanted_names: Set[Tuple[str, int]],
    known_self_fids: Optional[Dict[int, Tuple[str, int]]] = None,
) -> Dict[str, Tuple[int, int, int, int]]:
    """
    Vyhľadá požadované PhoenixFont / PhoenixFontDescriptorData deskriptory v zadanom .forge archíve.
    Ak sú známe self_fid z DataPC.forge, použije rýchly lookup cez zoznam záznamov.
    Vracia dict: name -> (cls_id, self_fid, target_fid, target_sz).
    """
    descs: Dict[str, Tuple[int, int, int, int]] = {}
    if not os.path.isfile(forge_path) or not wanted_names:
        return descs

    def _parse_font_entry(raw: bytes) -> Optional[Tuple[int, str, int, int]]:
        if len(raw) < 82 or raw[:8] != ANVIL_FRAME_MAGIC:
            return None
        _, c1 = struct.unpack_from("<II", raw, 19)
        f2 = 31 + c1
        if f2 + 35 > len(raw) or raw[f2 : f2 + 8] != ANVIL_FRAME_MAGIC:
            return None
        u2, c2 = struct.unpack_from("<II", raw, f2 + 19)
        if u2 != c2:
            return None
        pay2 = raw[f2 + 31 :]
        cls_id = struct.unpack_from("<I", pay2, 0)[0]
        if cls_id not in (PHOENIX_FONT_CLASS_ID, PHOENIX_FONTDESC_CLASS_ID):
            return None
        nlen = struct.unpack_from("<I", pay2, 8)[0]
        if not (0 < nlen < 200) or 12 + nlen > len(pay2):
            return None
        nm = pay2[12 : 12 + nlen].decode("latin1", "replace")
        if (nm, cls_id) not in wanted_names:
            return None
        io_pos = pay2.find(DESC_OUTER_TAG)
        if io_pos == -1 or io_pos + 48 > len(pay2):
            return None
        tfid, tsz = struct.unpack_from("<QI", pay2, io_pos + 36)
        return (cls_id, nm, tfid, tsz)

    with IomZipReader(forge_path) as rdp:
        ents = ForgeV29Reader(rdp).list_entries()
        if known_self_fids:
            for e in ents:
                if e.file_id not in known_self_fids:
                    continue
                b = rdp.read_at(e.offset, e.size)
                parsed = _parse_font_entry(b)
                if parsed is not None:
                    cls_id, nm, tfid, tsz = parsed
                    descs[nm] = (cls_id, e.file_id, tfid, tsz)
                    if len(descs) == len(wanted_names):
                        return descs

        if len(descs) < len(wanted_names):
            for e in ents:
                if not (64 <= e.size <= 4096):
                    continue
                b = rdp.read_at(e.offset, e.size)
                parsed = _parse_font_entry(b)
                if parsed is None:
                    continue
                cls_id, nm, tfid, tsz = parsed
                descs[nm] = (cls_id, e.file_id, tfid, tsz)
                if len(descs) == len(wanted_names):
                    break

    return descs


def discover_active_ui_fonts(
    game_dir: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, ActiveFontAsset]:
    """
    Dynamicky vyhľadá aktívne UI fonty a predpečené PHXFD/GFOF SDF atlasy v čistom DataPC.forge
    a DataPC_extra.forge (vrstva Layer 0 — DataPC_extra.forge prepisuje DataPC.forge) a priradí im
    zdrojový .forge archív (DataPC_asset_patch_*.forge alebo DataPC_asset.forge).
    """
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    datapc_live = os.path.join(game_dir, "DataPC.forge")
    datapc_bak = os.path.join(_get_backup_dir(game_dir), "DataPC.forge.bak")
    datapc_path = (
        datapc_bak
        if is_datapc_flego_patched(game_dir, datapc_live) and os.path.isfile(datapc_bak)
        else datapc_live
    )

    descs = _extract_ui_font_descriptors(datapc_path, _UI_FONT_TARGETS)

    extra_live = os.path.join(game_dir, "DataPC_extra.forge")
    if os.path.isfile(extra_live):
        extra_bak = os.path.join(_get_backup_dir(game_dir), "DataPC_extra.forge.bak")
        extra_path = (
            extra_bak
            if is_datapc_flego_patched(game_dir, extra_live) and os.path.isfile(extra_bak)
            else extra_live
        )
        known_self = {sfid: (nm, cls_id) for nm, (cls_id, sfid, _, _) in descs.items()}
        extra_descs = _extract_ui_font_descriptors(extra_path, _UI_FONT_TARGETS, known_self_fids=known_self)
        if extra_descs:
            descs.update(extra_descs)

    if not descs:
        return {}

    wanted_fids = {v[2] for v in descs.values()}
    fid_map: Dict[int, Tuple[str, int, int]] = {}
    patches = sorted(
        [
            p
            for p in glob.glob(os.path.join(game_dir, "DataPC_asset_patch_*.forge"))
            if not is_flego_micropatch(p)
        ],
        key=patch_sort_key,
        reverse=True,
    )
    base_asset = os.path.join(game_dir, "DataPC_asset.forge")
    if os.path.isfile(base_asset):
        patches.append(base_asset)

    for fp in patches:
        if len(fid_map) == len(wanted_fids):
            break
        with IomZipReader(fp) as ir:
            for e in ForgeV29Reader(ir).list_entries():
                if e.file_id in wanted_fids and e.file_id not in fid_map:
                    fid_map[e.file_id] = (fp, e.offset, e.size)

    result: Dict[str, ActiveFontAsset] = {}
    for nm, (cls_id, sfid, tfid, tsz) in descs.items():
        loc = fid_map.get(tfid)
        if not loc:
            continue
        fp, doff, actual_sz = loc
        if actual_sz != tsz:
            continue
        result[nm] = ActiveFontAsset(
            name=nm,
            class_id=cls_id,
            self_fid=sfid,
            target_fid=tfid,
            target_size=tsz,
            forge_path=fp,
            forge_name=os.path.basename(fp),
            data_offset=doff,
        )
    if len(result) < len(_UI_FONT_TARGETS):
        log(f"[UPOZORNENIE] Našli sa len {len(result)}/{len(_UI_FONT_TARGETS)} fontových balíkov.")
    return result


def patch_datapc_descriptors(
    clean_datapc_path: str,
    out_datapc_path: str,
    descriptor_updates: Dict[int, Tuple[int, int]],  # self_fid -> (new_target_fid, new_target_sz)
    allow_partial: bool = False,
) -> int:
    """
    Chirurgicky aktualizuje externé deskriptory v DataPC.forge / DataPC_extra.forge:
      - LocalizationPackage (delta = 0x29)
      - PhoenixFont (delta = 0x11)
      - PhoenixFontDescriptorData (delta = 0x4A)
    Prepočíta ich Adler-32(init=0) a zrekomprimuje výhradne dotknuté 64 KiB stránky.
    Všetky ostatné stránky sú skopírované surovo bit-po-bite bez rekompresie.
    """
    arch_name = os.path.basename(out_datapc_path)
    if not descriptor_updates:
        if allow_partial:
            game_dir = os.path.dirname(out_datapc_path)
            if (
                os.path.abspath(clean_datapc_path) != os.path.abspath(out_datapc_path)
                and is_datapc_flego_patched(game_dir, out_datapc_path)
            ):
                shutil.copy2(clean_datapc_path, out_datapc_path)
            return 0
        raise ValueError(f"Žiadne deskriptory na aktualizáciu v {arch_name}.")

    valid_deltas = (0x11, 0x29, 0x4A)
    touched_pages: Dict[int, bytearray] = {}
    updated_fids: Set[int] = set()

    with IomZipReader(clean_datapc_path) as r:
        if r.raw_mode:
            raise ValueError(f"{arch_name} nemá podporovanú hlavičku IomZip.")
        comp_type = r.comp_type
        uncomp_size = r.size
        v1, v2 = r.v1, r.v2
        in_super_offs = list(r.super_offs)

        v29 = ForgeV29Reader(r)
        for e in v29.list_entries():
            if e.file_id not in descriptor_updates:
                continue
            new_fid, new_sz = descriptor_updates[e.file_id]
            raw_entry = bytearray(r.read_at(e.offset, e.size))
            if raw_entry[:8] != ANVIL_FRAME_MAGIC:
                raise RuntimeError(f"Neočakávaná hlavička rámca 1 v {arch_name} (0x{e.file_id:x})")
            _, c1, _ = struct.unpack_from("<III", raw_entry, 19)
            f2_off = 31 + c1
            if f2_off + 31 > len(raw_entry) or raw_entry[f2_off : f2_off + 8] != ANVIL_FRAME_MAGIC:
                raise RuntimeError(f"Neočakávaná hlavička rámca 2 v {arch_name} (0x{e.file_id:x})")
            u2, c2, old_chk2 = struct.unpack_from("<III", raw_entry, f2_off + 19)
            if u2 != c2 or f2_off + 31 + c2 != len(raw_entry):
                raise RuntimeError(f"Neočakávaný komprimovaný rámec 2 v {arch_name} (0x{e.file_id:x})")

            pay2 = bytearray(raw_entry[f2_off + 31 :])
            if anvil_adler32_zero(bytes(pay2)) != old_chk2:
                raise RuntimeError(f"Kontrolný súčet Adler-32(init=0) nesedí v {arch_name} (0x{e.file_id:x})")

            i_outer = pay2.find(DESC_OUTER_TAG)
            if i_outer == -1 or i_outer + 48 > len(pay2):
                raise RuntimeError(f"Nepodarilo sa nájsť DESC_OUTER_TAG v {arch_name} (0x{e.file_id:x})")

            old_outer_sz = struct.unpack_from("<I", pay2, i_outer + 8)[0]
            _, old_target_sz = struct.unpack_from("<QI", pay2, i_outer + 36)
            delta = old_outer_sz - old_target_sz
            if delta not in valid_deltas:
                raise RuntimeError(
                    f"Neočakávaný delta offset 0x{delta:x} v {arch_name} (0x{e.file_id:x}, "
                    f"outer={old_outer_sz}, target={old_target_sz})"
                )

            pat_old_sz = struct.pack("<I", old_target_sz)
            tail_off = pay2.find(pat_old_sz, i_outer + 48)
            if tail_off == -1 or pay2.find(pat_old_sz, tail_off + 4) != -1:
                raise RuntimeError(
                    f"Nepodarilo sa jednoznačne nájsť koncovú veľkosť {old_target_sz} v {arch_name} (0x{e.file_id:x})"
                )

            struct.pack_into("<I", pay2, i_outer + 8, new_sz + delta)
            struct.pack_into("<QI", pay2, i_outer + 36, new_fid, new_sz)
            struct.pack_into("<I", pay2, tail_off, new_sz)

            new_chk2 = anvil_adler32_zero(bytes(pay2))
            struct.pack_into("<I", raw_entry, f2_off + 27, new_chk2)
            raw_entry[f2_off + 31 :] = pay2
            if len(raw_entry) != e.size:
                raise RuntimeError(f"Zmenila sa dĺžka deskriptoru v {arch_name} (0x{e.file_id:x}): {len(raw_entry)} != {e.size}")

            # Zápis upraveného záznamu do dotknutých 64 KiB stránok
            cur = 0
            while cur < len(raw_entry):
                vpos = e.offset + cur
                gpage, poff = divmod(vpos, PAGE_SIZE)
                if gpage not in touched_pages:
                    expected_len = min(PAGE_SIZE, uncomp_size - gpage * PAGE_SIZE)
                    touched_pages[gpage] = bytearray(r.read_at(gpage * PAGE_SIZE, expected_len))
                take = min(len(touched_pages[gpage]) - poff, len(raw_entry) - cur)
                touched_pages[gpage][poff : poff + take] = raw_entry[cur : cur + take]
                cur += take

            updated_fids.add(e.file_id)

    if not updated_fids and allow_partial:
        game_dir = os.path.dirname(out_datapc_path)
        if (
            os.path.abspath(clean_datapc_path) != os.path.abspath(out_datapc_path)
            and is_datapc_flego_patched(game_dir, out_datapc_path)
        ):
            shutil.copy2(clean_datapc_path, out_datapc_path)
        return 0

    missing = set(descriptor_updates.keys()) - updated_fids
    if missing and not allow_partial:
        raise RuntimeError(
            f"V {arch_name} sa nenašli všetky cieľové deskriptory: "
            + ", ".join(f"0x{m:x}" for m in sorted(missing))
        )

    num_pages = (uncomp_size + PAGE_SIZE - 1) // PAGE_SIZE
    num_supers = (num_pages + SUPERCHUNK_PAGES - 1) // SUPERCHUNK_PAGES
    if num_supers != len(in_super_offs):
        raise RuntimeError(f"Nekonzistentný počet super-chunkov v {arch_name}.")

    tmp_path = out_datapc_path + ".tmp"
    out_super_offs = [0xFFFFFFFFFFFFFFFF] * 1024

    with open(clean_datapc_path, "rb") as fin, open(tmp_path, "wb") as fout:
        fout.write(b"\x00" * 0x2017)

        for si in range(num_supers):
            in_so = in_super_offs[si]
            fin.seek(in_so)
            in_tbl = fin.read(0x2000)

            out_so = fout.tell()
            out_super_offs[si] = out_so
            out_tbl = bytearray(0x2000)
            fout.write(out_tbl)

            pos = fout.tell()
            pad = _align_up(pos, SECTOR_ALIGN) - pos
            if pad:
                fout.write(b"\x00" * pad)

            p_start = si * SUPERCHUNK_PAGES
            p_end = min(num_pages, p_start + SUPERCHUNK_PAGES)

            for pi, gpage in enumerate(range(p_start, p_end)):
                if gpage in touched_pages:
                    page = bytes(touched_pages[gpage])
                    if comp_type == 12:
                        comp = zlib.compress(page, 9)
                    elif comp_type == 3:
                        comp = lz4.block.compress(page, store_size=False)
                    else:
                        raise ValueError(f"Nepodporovaný typ kompresie IomZip: {comp_type}")
                    stored = comp if len(comp) < len(page) else page
                else:
                    in_rel, in_csz = struct.unpack_from("<II", in_tbl, pi * 8)
                    fin.seek(in_so + in_rel)
                    stored = fin.read(in_csz)

                cur_pos = fout.tell()
                struct.pack_into("<II", out_tbl, pi * 8, cur_pos - out_so, len(stored))
                fout.write(stored)

                if gpage != num_pages - 1:
                    end_pos = fout.tell()
                    pad = _align_up(end_pos, SECTOR_ALIGN) - end_pos
                    if pad:
                        fout.write(b"\x00" * pad)

            end_super = fout.tell()
            fout.seek(out_so)
            fout.write(out_tbl)
            fout.seek(end_super)

        eof_pos = fout.tell()
        final_file_size = eof_pos + 15
        fout.write(IOMZIP_MAGIC)
        fout.write(struct.pack("<Q", final_file_size))

        fout.seek(0)
        fout.write(IOMZIP_MAGIC)
        fout.write(struct.pack("<HIHQ", v1, comp_type, v2, uncomp_size))
        for off in out_super_offs:
            fout.write(struct.pack("<Q", off))

    # Self-check zapísaného dočasného súboru pre všetky triedy deskriptorov (LocPack + Font + FontDesc)
    expected_fids = updated_fids if allow_partial else set(descriptor_updates.keys())
    checked_fids: Set[int] = set()
    with IomZipReader(tmp_path) as rchk:
        for e in ForgeV29Reader(rchk).list_entries():
            if e.file_id not in expected_fids:
                continue
            exp_fid, exp_sz = descriptor_updates[e.file_id]
            raw = rchk.read_at(e.offset, e.size)
            _, c1 = struct.unpack_from("<II", raw, 19)
            f2_off = 31 + c1
            _, c2, chk2 = struct.unpack_from("<III", raw, f2_off + 19)
            pay2 = raw[f2_off + 31 : f2_off + 31 + c2]
            if anvil_adler32_zero(pay2) != chk2:
                os.remove(tmp_path)
                raise RuntimeError(f"Self-check Adler-32(init=0) zlyhal v {arch_name} pre 0x{e.file_id:x}")
            io_pos = pay2.find(DESC_OUTER_TAG)
            actual_fid, actual_sz = struct.unpack_from("<QI", pay2, io_pos + 36)
            if (actual_fid, actual_sz) != (exp_fid, exp_sz):
                os.remove(tmp_path)
                raise RuntimeError(
                    f"Self-check {arch_name} zlyhal pre 0x{e.file_id:x}: "
                    f"získané {(actual_fid, actual_sz)}, očakávané {(exp_fid, exp_sz)}"
                )
            checked_fids.add(e.file_id)

    if checked_fids != expected_fids:
        os.remove(tmp_path)
        raise RuntimeError(f"Self-check {arch_name} nenašiel všetky očakávané deskriptory.")

    os.replace(tmp_path, out_datapc_path)
    return len(updated_fids)


def register_patch_in_streaminginstall(
    clean_ini_path: str,
    live_ini_path: str,
    patch_num: int,
    max_official_patch: int,
) -> None:
    """
    Zaregistruje Data<Platform>_asset_patch_<N+1>.forge=3 do streaminginstall.ini
    hneď za posledný oficiálny patch riadok (so zachovaním CRLF).
    """
    src_path = clean_ini_path if os.path.isfile(clean_ini_path) else live_ini_path
    if not os.path.isfile(src_path):
        raise FileNotFoundError(f"Chýba súbor {src_path}")

    with open(src_path, "r", encoding="utf-8", newline="") as f:
        raw = f.read()

    newline = "\r\n" if "\r\n" in raw else "\n"
    cleaned = _strip_ini_patch_lines(raw, remove_above=max_official_patch)
    lines = cleaned.splitlines(keepends=True)

    target_entry = f"Data<Platform>_asset_patch_{patch_num:02d}.forge=3{newline}"
    out: List[str] = []
    inserted = False
    for ln in lines:
        out.append(ln)
        m = _INI_ASSET_PATCH_RE.match(ln.rstrip("\r\n"))
        if m and int(m.group(2)) == max_official_patch and not inserted:
            if not ln.endswith(("\r\n", "\n")):
                out[-1] = ln + newline
            out.append(target_entry)
            inserted = True

    if not inserted:
        last_asset_idx = -1
        for i, ln in enumerate(out):
            if _INI_ASSET_PATCH_RE.match(ln.rstrip("\r\n")):
                last_asset_idx = i
        if last_asset_idx != -1:
            if not out[last_asset_idx].endswith(("\r\n", "\n")):
                out[last_asset_idx] += newline
            out.insert(last_asset_idx + 1, target_entry)
        else:
            raise RuntimeError("V streaminginstall.ini sa nenašla sekcia Data<Platform>_asset_patch_*.forge.")

    tmp_path = live_ini_path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="") as f:
        f.write("".join(out))
    os.replace(tmp_path, live_ini_path)


def install_cas_micropatch(
    game_dir: str,
    latest_patch_path: str,
    max_patch_num: int,
    encoded_packs: List[Tuple[ActiveLocPack, bytes]],
    extra_descriptor_assets: Optional[List[Tuple[int, bytes]]] = None,
) -> str:
    """
    Nainštaluje autentický Anvil CAS mikropatch:
      1. Vytvorí/obnoví čisté zálohy v _FLEGO_BACKUP\\.
      2. Vytvorí DataPC_asset_patch_<max+1>.forge s pravými xxHash64 file_id
         (pre lokalizačné balíky aj upravené SK/CZ fonty a SDF atlasy).
      3. Chirurgicky aktualizuje deskriptory v DataPC.forge aj DataPC_extra.forge
         (Adler-32(init=0), len dotknuté stránky).
      4. Zaregistruje nový mikropatch v streaminginstall.ini.
      5. Uloží flego_state.json na spoľahlivú detekciu updatov a obnovu.
    """
    datapc_bak, ini_bak, extra_bak = ensure_clean_official_backups(game_dir)

    patch_num = max_patch_num + 1
    patch_filename = f"DataPC_asset_patch_{patch_num:02d}.forge"
    out_forge = os.path.join(game_dir, patch_filename)

    modified_assets: List[Tuple[int, int, bytes]] = []
    descriptor_updates: Dict[int, Tuple[int, int]] = {}
    patched_fids_hex: List[str] = []
    patched_font_self_hex: List[str] = []

    for pack, blob in encoded_packs:
        new_fid = compute_asset_fid(blob)
        modified_assets.append((new_fid, new_fid, blob))
        descriptor_updates[pack.self_fid] = (new_fid, len(blob))
        patched_fids_hex.append(f"0x{new_fid:016x}")

    if extra_descriptor_assets:
        for self_fid, blob in extra_descriptor_assets:
            new_fid = compute_asset_fid(blob)
            modified_assets.append((new_fid, new_fid, blob))
            descriptor_updates[self_fid] = (new_fid, len(blob))
            patched_fids_hex.append(f"0x{new_fid:016x}")
            patched_font_self_hex.append(f"0x{self_fid:016x}")

    # Odstránenie starých Flego mikropatchov (ak majú iné číslo)
    out_abs = os.path.abspath(out_forge)
    for old_mp in find_flego_micropatches(game_dir):
        if os.path.abspath(old_mp) != out_abs:
            try:
                os.remove(old_mp)
            except OSError:
                pass

    build_micropatch_forge(out_forge, latest_patch_path, modified_assets)
    patch_datapc_descriptors(
        datapc_bak,
        os.path.join(game_dir, "DataPC.forge"),
        descriptor_updates,
        allow_partial=False,
    )
    extra_updated = 0
    if extra_bak is not None and os.path.isfile(extra_bak):
        extra_updated = patch_datapc_descriptors(
            extra_bak,
            os.path.join(game_dir, "DataPC_extra.forge"),
            descriptor_updates,
            allow_partial=True,
        )
    register_patch_in_streaminginstall(
        ini_bak,
        os.path.join(game_dir, "streaminginstall.ini"),
        patch_num,
        max_patch_num,
    )

    _save_flego_state(
        game_dir,
        {
            "patch_filename": patch_filename,
            "patch_num": patch_num,
            "base_max_patch": max_patch_num,
            "extra_patched": extra_updated > 0,
            "patched_fids": patched_fids_hex,
            "patched_self_fids": [f"0x{sf:016x}" for sf in sorted(descriptor_updates.keys())],
            "patched_font_self_fids": sorted(patched_font_self_hex),
        },
    )
    return out_forge


def restore_flego_modifications(game_dir: str) -> int:
    """
    Bezpečne obnoví pôvodné súbory hry a odstráni všetky Flego mikropatche.
    Ak Ubisoft medzitým aktualizoval DataPC.forge, neprepíše novší oficiálny súbor starou zálohou.
    """
    restored = 0
    bdir = _get_backup_dir(game_dir)
    state = load_flego_state(game_dir)
    datapc_live = os.path.join(game_dir, "DataPC.forge")
    datapc_bak = os.path.join(bdir, "DataPC.forge.bak")
    extra_live = os.path.join(game_dir, "DataPC_extra.forge")
    extra_bak = os.path.join(bdir, "DataPC_extra.forge.bak")
    ini_live = os.path.join(game_dir, "streaminginstall.ini")
    ini_bak = os.path.join(bdir, "streaminginstall.ini.bak")

    live_patched = is_datapc_flego_patched(game_dir, datapc_live)
    extra_patched = is_datapc_flego_patched(game_dir, extra_live) if os.path.isfile(extra_live) else False
    flego_patch_nums: Set[int] = set()
    if state.get("patch_num"):
        try:
            flego_patch_nums.add(int(state["patch_num"]))
        except (TypeError, ValueError):
            pass
    for mp in find_flego_micropatches(game_dir):
        pno = patch_sort_key(mp)[0]
        if pno > 0:
            flego_patch_nums.add(pno)

    if os.path.isfile(datapc_bak):
        if live_patched:
            shutil.copy2(datapc_bak, datapc_live)
            print("[OK] Obnovený pôvodný DataPC.forge zo zálohy.")
            restored += 1
        else:
            print("[*] DataPC.forge už je čistý / aktualizovaný hrou — ponechávam aktuálnu verziu.")

    if os.path.isfile(extra_bak):
        if extra_patched:
            shutil.copy2(extra_bak, extra_live)
            print("[OK] Obnovený pôvodný DataPC_extra.forge zo zálohy.")
            restored += 1
        else:
            print("[*] DataPC_extra.forge už je čistý / aktualizovaný hrou — ponechávam aktuálnu verziu.")

    if os.path.isfile(ini_live):
        max_off = _get_max_official_patch_num(game_dir)
        base_max = state.get("base_max_patch")
        if os.path.isfile(ini_bak) and (base_max is None or max_off <= int(base_max)):
            shutil.copy2(ini_bak, ini_live)
            print("[OK] Obnovený pôvodný streaminginstall.ini zo zálohy.")
            restored += 1
        elif flego_patch_nums:
            with open(ini_live, "r", encoding="utf-8", newline="") as f:
                raw_ini = f.read()
            cleaned = _strip_ini_patch_lines(raw_ini, remove_nums=flego_patch_nums)
            if cleaned != raw_ini:
                with open(ini_live, "w", encoding="utf-8", newline="") as f:
                    f.write(cleaned)
                print("[OK] Odstránený Flego riadok zo streaminginstall.ini.")
                restored += 1

    # Obnova starších .forge.bak záloh (režim --mode inplace)
    for fn in os.listdir(game_dir):
        if fn.startswith("DataPC_asset_patch_") and fn.endswith(".forge.bak"):
            bak = os.path.join(game_dir, fn)
            orig = bak[:-4]
            shutil.copy2(bak, orig)
            os.remove(bak)
            print(f"[OK] Obnovené zo zálohy: {os.path.basename(orig)}")
            restored += 1

    # Odstránenie všetkých Flego mikropatchov (len s podpisom FLEGO_MICROPATCH_UID)
    for mp in find_flego_micropatches(game_dir):
        try:
            os.remove(mp)
            print(f"[OK] Odstránený Flego mikropatch: {os.path.basename(mp)}")
            restored += 1
        except OSError as exc:
            print(f"[UPOZORNENIE] Nepodarilo sa odstrániť {os.path.basename(mp)}: {exc}")

    # Vyčistenie _FLEGO_BACKUP\
    if os.path.isdir(bdir):
        shutil.rmtree(bdir, ignore_errors=True)

    return restored
