# Skull and Bones — TEXT TOOL (Flego)

![Engine](https://img.shields.io/badge/Engine-Ubisoft%20Anvil%20(.forge%20%2F%20IomZip)-0E1128?style=flat-square)
![Platform](https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64-0078D6?style=flat-square)
![Format](https://img.shields.io/badge/V%C3%BDstup-DataPC__asset__patch__%3CN%2B1%3E.forge-orange?style=flat-square)
![Sharing](https://img.shields.io/badge/Zdie%C4%BEanie-exe%20%2B%20ORIGINAL.TXT%20%2B%20PREKLAD.TXT-2EA44F?style=flat-square)

Samostatný lokalizačný nástroj pre hru **Skull and Bones** na priamy **export a import herných textov** s automatickou tvorbou a aktualizáciou minimálneho mikropatchu (`DataPC_asset_patch_<oficiálny_max + 1>.forge`).

**Zdieľajú sa výhradne 3 súbory** (žiadny `BALICEK_NA_ZDIELANIE\`, žiadne `.zip`, žiadny manifest):
1. `SkullAndBones_TEXT_TOOL_Flego.exe`
2. `ORIGINAL.TXT`
3. `PREKLAD.TXT` (preložený)

> **Upozornenie k anti-cheat ochrane (BattlEye):**
> Nástroj **nikdy nemení** spustiteľný súbor `skullandbones.exe`, knižnice DLL, súbory `battleye\` ani pamäť procesu, a v predvolenom režime **neupravuje ani pôvodné `.forge` archívy hry** (generuje iba minimálny mikropatch s lokalizačnými tabuľkami pri zachovaní presných pôvodných `file_id` a presných veľkostí súborov). Napriek tomu pri always-online hre s ochranou BattlEye akákoľvek neoficiálna úprava archívu nesie riziko — použitie je na vlastné riziko.

---

## Ako nástroj funguje

### Pre hráčov (inštalácia prekladu na ľubovoľnom PC)
1. Umiestni vedľa seba súbory **`SkullAndBones_TEXT_TOOL_Flego.exe`**, **`ORIGINAL.TXT`** a **`PREKLAD.TXT`**.
2. Spusti `SkullAndBones_TEXT_TOOL_Flego.exe`.
3. Nástroj:
   - automaticky nájde priečinok hry na ľubovoľnom disku,
   - načíta aktívne lokalizačné tabuľky priamo z čistého `DataPC.forge` (pri aktívnom preklade zo zálohy `_FLEGO_BACKUP\DataPC.forge.bak`),
   - odstráni prípadný zastaraný Flego mikropatch s nižším číslom,
   - zakóduje všetkých 6 anglických tabuliek (`English(US)`, `English(US)_Subtitles`, `English(US)_MTM`, `English(US)_Subtitles_MTM`, `English(Censored)`, `English(Censored)_Subtitles`) s **dynamickým delením bánk** (`true_id = base_sid + sub_id`, limit `65 535 B` na banku),
   - automaticky **upraví herné fonty a SDF atlasy** pre plnú podporu **slovenskej aj českej diakritiky** (`40/40` znakov vrátane `čďĺľňŕřťůČĎĹĽŇŔŘŤŮ`),
   - vytvorí nový mikropatch s **adekvátnym číslom** (`DataPC_asset_patch_<oficiálny_max + 1>.forge`) a pravými `xxHash64` `file_id`,
   - chirurgicky aktualizuje 6 lokalizačných deskriptorov v `DataPC.forge` a 3 fontové deskriptory v **`DataPC.forge` aj `DataPC_extra.forge`** (prepočítaný `Adler-32(init=0)`) a zaregistruje mikropatch v `streaminginstall.ini`, so zálohou v `_FLEGO_BACKUP\`.

### Pre prekladateľa (prvý export & ďalšie aktualizácie po patchi hry)
1. **Prvý export alebo aktualizácia po patchi hry:**
   - Spusti `SkullAndBones_TEXT_TOOL_Flego.exe` **bez** `ORIGINAL.TXT` a `PREKLAD.TXT` (alebo s `--update`).
   - Nástroj vyexportuje najnovšie oficiálne texty z hry (ignoruje starý Flego mikropatch).
   - Ak máš uloženú predchádzajúcu prekladovú pamäť (`%LOCALAPPDATA%\Flego_SnB_Tool\tm_en.json`, ktorá sa ukladá automaticky pri každom importe), **ponúkne prenesenie všetkých už preložených viet** do nového `PREKLAD.TXT`, takže po aktualizácii hry doprekladáš iba nové vety!
2. **Import a vytvorenie nového mikropatchu:**
   - Keď `ORIGINAL.TXT` a `PREKLAD.TXT` existujú, opätovné spustenie `SkullAndBones_TEXT_TOOL_Flego.exe` ich naimportuje, starý Flego mikropatch vymaže a nainštaluje nový s číslom `oficiálny_max + 1`.

---

## Podpora slovenskej a českej diakritiky (úprava fontov)

Predvolene pri každom importe (`--mode micropatch`) nástroj automaticky upraví herné UI fonty aj predpečené SDF atlasy tak, aby sa **všetkých 40 slovenských a českých znakov** (`áäčďéěíĺľňóôŕřšťúůýž` / `ÁÄČĎÉĚÍĹĽŇÓÔŔŘŠŤÚŮÝŽ`) vykresľovalo korektne bez bielych štvorčekov (`█`) a bez veľkých kapitálok uprostred slov:

- **`SplinteredLiberty.ttf`** (`38` UI štýlov — nadpisy, karty v nastaveniach): doplnených 18 chýbajúcich SK/CZ glyfov (`čďĺľňŕřťůČĎĹĽŇŔŘŤŮ`) ako štandardné TrueType kontúry zo základných tvarov a znamienok.
- **`NotoSansCJK-Medium_Primary_Base` (`PHXFD`/`GFOF`)**: predpečené 8-bitové SDF bitmapy pre všetkých 18 doplnených SK/CZ znakov zo `SplinteredLiberty.ttf` do Slotu 0 (zoradené podľa `(-bmp_h, -cp)`) a odstránené ALL-CAPS duplikáty (`AgencyGothicCT-Bold`) z fallback slotu.
- **`NotoSansCJK-Regular_Secondary_Base` (`PHXFD`/`GFOF`)**: predpečené 8-bitové SDF bitmapy pre všetkých 18 chýbajúcich SK/CZ znakov priamo z `BarlowCondensed-Regular.ttf` (`19` UI štýlov — opisy, dialógy, titulky, chat) do Slotu 0 a odstránené ALL-CAPS duplikáty (`AgencyGothicCT-Light`) z fallback slotu.
- **`LemonTuesday`** (`1` štýl — ručne písané poznámky): už obsahuje všetkých 40 SK/CZ znakov priamo v hre.

Všetky upravené fontové súbory sú priamo súčasťou rovnakého mikropatchu `DataPC_asset_patch_<N+1>.forge` a ich deskriptory sa aktualizujú v **`DataPC.forge` aj `DataPC_extra.forge`** (keďže `DataPC_extra.forge` sa v `streaminginstall.ini` načítava neskôr ako `DataPC.forge` a prepisoval by upravené fonty pôvodnými) — **stále sa zdieľajú výhradne 3 súbory** (`SkullAndBones_TEXT_TOOL_Flego.exe`, `ORIGINAL.TXT`, `PREKLAD.TXT`). Úpravu fontov možno v prípade potreby vypnúť prepínačom `--no-fonts`.

---

## Technická architektúra (Ubisoft Anvil)

- **Autoritatívny index:** `DataPC.forge` (`ClassID = 0x6e3c9c6f`) pre lokalizačné tabuľky a `DataPC.forge` + `DataPC_extra.forge` pre UI fonty (`PhoenixFont`, `PhoenixFontDescriptorData`) — žiadne napevno zakódované `file_id` ani čísla patchov. Pri inštalácii prekladu sa aktualizujú iba dotknuté deskriptory (so zachovaním presnej dĺžky záznamu a kontrolného súčtu `Adler-32(init=0)`) a nový patch sa zaregistruje v `streaminginstall.ini`.
- **Content-Addressed `file_id`:** každý lokalizačný balík v `DataPC_asset_patch_<N+1>.forge` používa skutočný `xxHash64(blob, seed=0)` rovnako ako oficiálne archívy hry.
- **Rozpoznávanie vlastného mikropatchu a zálohy:** každý Flego mikropatch má podpis v `GlobalMetaFile` `uid = 0x464C45474F534E42` (`"FLEGOSNB"`). Originálny `DataPC.forge`, `DataPC_extra.forge` a `streaminginstall.ini` sú uložené nezávisle v `_FLEGO_BACKUP\`. Po oficiálnej aktualizácii hry nástroj automaticky zistí, že archívy už neodkazujú na starý Flego patch, obnoví čistú zálohu z novej verzie hry a bezpečne vytvorí nový mikropatch s vyšším číslom.
- **Kontajner:** `IomZip v1` (LZ4/Zlib, 64 KiB stránky zarovnané na 512 B sektory + 15 B pätička) obsahujúci `scimitar v29` (`.forge`).
- **Kódovanie textov:** vlastný NumPy Re-Pair slovníkový enkóder s plnou slovenskou/českou diakritikou (Unicode BMP) a **dynamickým delením bánk** podľa `true_id = base_sid + sub_id`, vďaka čomu slovenské titulky ani opisy nikdy neprekročia 16-bitový limit `65 535 B` na banku.
- **Povinný round-trip self-check:** po každom zakódovaní sa balík, `DataPC_asset_patch_<N+1>.forge` aj aktualizovaný `DataPC.forge` spätne overia.

---

## Parametre príkazového riadku

```powershell
# Vypísať všetky aktívne lokalizačné balíky z DataPC.forge
.\SkullAndBones_TEXT_TOOL_Flego.exe --list-langs

# Aktualizovať ORIGINAL.TXT a PREKLAD.TXT po novom patchi so zachovaním doterajšieho prekladu
.\SkullAndBones_TEXT_TOOL_Flego.exe --update

# Exportovať úplne nanovo bez prenosu z prekladovej pamäte
.\SkullAndBones_TEXT_TOOL_Flego.exe --export --fresh

# Exportovať iný jazyk (napr. poľštinu)
.\SkullAndBones_TEXT_TOOL_Flego.exe --export --lang pl

# Režim A (predvolený): samostatný mikropatch DataPC_asset_patch_<N+1>.forge
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --mode micropatch

# Režim B (záložný): in-place úprava najnovšieho oficiálneho patch_*.forge (automatická .bak záloha)
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --mode inplace

# Vytvoriť mikropatch len vedľa nástroja (nezasahovať do priečinka hry)
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --no-install

# Odstrániť diakritiku pri balení (ak by ju niektorý font nezobrazoval)
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --strip-diacritics

# Importovať len texty bez úpravy fontov a SDF atlasov
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --no-fonts

# Nezahrnovať English(Censored) tabuľky pri importe
.\SkullAndBones_TEXT_TOOL_Flego.exe --import --no-censored

# Skontrolovať rozdiely v herných tagoch/premenných a vytvoriť TAG_REPORT.txt (bez tvorby .forge)
.\SkullAndBones_TEXT_TOOL_Flego.exe --check-tags

# Bezpečne odstrániť Flego mikropatch a obnoviť prípadné .bak zálohy
.\SkullAndBones_TEXT_TOOL_Flego.exe --restore
```

> **Poznámka ku kontrole tagov (`TAG_REPORT.txt`):**
> Pri importe alebo spustení s `--check-tags` nástroj automaticky skontroluje zhodu technických tagov a premenných (`[...]`, `{...}`, `%d`/`%s`/`%.1f`, `<font>`/`<i>`). Dvojité hranaté zátvorky **`[[text]]`** (napr. `[[scoffs]]` → `[[posmieva sa]]`) sa považujú za bežný herný text a **nie sú** hlásené ako chyba. Ak sa nájdu skutočné rozdiely, nástroj zapíše lokálny report `TAG_REPORT.txt` s presnými číslami riadkov, chýbajúcimi/nadbytočnými tagmi a riadkami `ORIGINAL` / `PREKLAD` pre rýchlu opravu (pri 0 rozdieloch sa prípadný starý `TAG_REPORT.txt` odstráni).

> **Poznámka k `streaminginstall.ini` a `--restore`:**
> Predvolený režim `--mode micropatch` automaticky zaregistruje `Data<Platform>_asset_patch_<N+1>.forge=3` v `streaminginstall.ini` a aktualizuje príslušné deskriptory v `DataPC.forge` aj `DataPC_extra.forge`. Príkaz `--restore` vráti pôvodný `DataPC.forge`, `DataPC_extra.forge` aj `streaminginstall.ini` zo zálohy `_FLEGO_BACKUP\` a bezpečne zmaže Flego mikropatch (ak hra medzitým dostala novší oficiálny patch, novšie oficiálne archívy nikdy neprepíše starou zálohou).

---

## Zostavenie zo zdrojového kódu

```powershell
powershell -ExecutionPolicy Bypass -File ".\Tool_Source\build_exe.ps1"
```

Zdrojové moduly v `Tool_Source\`:
- `snb_forge_io.py` — discovery aktívnych balíkov a fontov v `DataPC.forge` / `DataPC_extra.forge`, podpis/filtrovanie Flego mikropatchov, `IomZipReader` / `ForgeV29Reader`, zapisovač `scimitar v29` + `IomZip v1`, chirurgická aktualizácia `DataPC.forge` a `DataPC_extra.forge` (`LocalizationPackage`, `PhoenixFont`, `PhoenixFontDescriptorData`) a registrácia v `streaminginstall.ini`.
- `snb_font_patcher.py` — syntéza chýbajúcich SK/CZ glyfov v `SplinteredLiberty.ttf` a vektorový NumPy generátor 8-bitových SDF bitmap pre `PHXFD`/`GFOF` atlasy (`Primary_Base`, `Secondary_Base`).
- `snb_locpack_codec.py` — bezstratový Re-Pair dekóder + NumPy adaptívny enkóder s dynamickým delením bánk podľa `true_id = base_sid + sub_id`.
- `snb_text_tool.py` — Flego 2-krokový CLI nástroj s automatickou prekladovou pamäťou a multi-PC importom bez manifestu.
