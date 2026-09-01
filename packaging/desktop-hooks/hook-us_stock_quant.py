from PyInstaller.utils.hooks import collect_submodules

hiddenimports = collect_submodules("us_stock_quant")
