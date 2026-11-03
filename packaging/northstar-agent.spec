# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

root = Path(SPECPATH).resolve().parent
datas = [
    (str(root / "data"), "data"),
    (str(root / "backend" / "alembic.ini"), "backend"),
    (str(root / "backend" / "alembic"), "backend/alembic"),
    (str(root / "backend" / "scripts" / "autoquant_model_researcher.py"), "backend/scripts"),
    (str(root / "third_party" / "tradingagents"), "third_party/tradingagents"),
    (str(root / "third_party" / "autoquant-v2"), "third_party/autoquant-v2"),
]
hidden = (
    collect_submodules("us_stock_quant")
    + collect_submodules("tradingagents")
    + collect_submodules("autoquant")
)

a = Analysis(
    [str(root / "packaging" / "agent_entry.py")],
    pathex=[
        str(root / "backend" / "src"),
        str(root / "third_party" / "tradingagents"),
        str(root / "third_party" / "autoquant-v2"),
    ],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[str(root / "packaging" / "desktop-hooks")],
    excludes=[
        "pytest",
        "IPython",
        "notebook",
        "us_stock_quant.infrastructure.analytics_oracle",
        "quantstats",
        "skfolio",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="northstar-agent", console=True)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="northstar-agent")
