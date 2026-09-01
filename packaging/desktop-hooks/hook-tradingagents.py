from PyInstaller.utils.hooks import collect_data_files, collect_submodules

datas = collect_data_files("tradingagents")
hiddenimports = collect_submodules("tradingagents")
