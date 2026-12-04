"""Entry point for the original-folder shortcut."""
import os
from pathlib import Path
import sys
import webbrowser


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--serve-final':
            from colorist_core.final_gallery import serve
            serve(sys.argv[2])
        elif sys.argv[1] == '--serve-work':
            from colorist_core.preview import serve
            serve(sys.argv[2], int(sys.argv[3]), fallback_port=True)
        else:
            from colorist_core.preview import launch
            address = launch(Path(sys.argv[1]), open_browser=False)
            if not webbrowser.open(address + '/#view=library'):
                raise RuntimeError(f'工作台已启动，请在浏览器中打开 {address}/#view=library')
    except Exception as error:
        if os.name != 'nt' or sys.argv[1:2] in (['--serve-final'], ['--serve-work']):
            raise
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(error), '调色工作台', 0x10)
        raise SystemExit(1)
