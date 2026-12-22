$ErrorActionPreference = "Stop"

$ToolSource = Split-Path -Parent $MyInvocation.MyCommand.Path
$OutDir = Split-Path -Parent $ToolSource
$BuildWork = Join-Path $ToolSource "_pyinstaller_build"

if (Test-Path $BuildWork) {
    Remove-Item -Recurse -Force $BuildWork
}
New-Item -ItemType Directory -Force -Path $BuildWork | Out-Null

Write-Host "[1/1] Zostavujem SkullAndBones_TEXT_TOOL_Flego.exe ..." -ForegroundColor Cyan
python -m PyInstaller `
    --noconfirm `
    --clean `
    --onefile `
    --console `
    --name "SkullAndBones_TEXT_TOOL_Flego" `
    --distpath $OutDir `
    --workpath (Join-Path $BuildWork "cli_work") `
    --specpath $BuildWork `
    --paths $ToolSource `
    --hidden-import lz4.block `
    --hidden-import numpy `
    --hidden-import xxhash `
    --hidden-import fontTools.ttLib `
    --hidden-import fontTools.ttLib.tables._c_m_a_p `
    --hidden-import fontTools.ttLib.tables._g_l_y_f `
    --hidden-import fontTools.ttLib.tables._h_m_t_x `
    --hidden-import fontTools.ttLib.tables._h_e_a_d `
    --hidden-import fontTools.ttLib.tables._h_h_e_a `
    --hidden-import fontTools.ttLib.tables._l_o_c_a `
    --hidden-import fontTools.ttLib.tables._m_a_x_p `
    --hidden-import fontTools.ttLib.tables._n_a_m_e `
    --hidden-import fontTools.ttLib.tables._p_o_s_t `
    --hidden-import fontTools.ttLib.tables._c_v_t `
    --hidden-import fontTools.ttLib.tables._f_p_g_m `
    --hidden-import fontTools.ttLib.tables._p_r_e_p `
    --hidden-import fontTools.ttLib.tables._g_a_s_p `
    --hidden-import fontTools.ttLib.tables.O_S_2f_2 `
    --hidden-import fontTools.ttLib.tables.G_D_E_F_ `
    --hidden-import fontTools.ttLib.tables.G_P_O_S_ `
    --hidden-import fontTools.ttLib.tables.G_S_U_B_ `
    --hidden-import fontTools.ttLib.tables.F_F_T_M_ `
    --hidden-import fontTools.pens.recordingPen `
    --hidden-import fontTools.pens.transformPen `
    --hidden-import fontTools.pens.ttGlyphPen `
    --exclude-module PyQt6 `
    --exclude-module matplotlib `
    --exclude-module PIL `
    --exclude-module scipy `
    (Join-Path $ToolSource "snb_text_tool.py")

if ($LASTEXITCODE -ne 0) { throw "Build SkullAndBones_TEXT_TOOL_Flego.exe zlyhal." }

Remove-Item -Recurse -Force $BuildWork -ErrorAction SilentlyContinue
Write-Host "[OK] Hotovo: $(Join-Path $OutDir 'SkullAndBones_TEXT_TOOL_Flego.exe')" -ForegroundColor Green
