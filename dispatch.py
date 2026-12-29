"""不用安裝就能執行的入口：``python <skill 目錄>/dispatch.py send handoff/x.brief.md``。

直接執行時 Python 會把本檔所在目錄放進匯入路徑，所以從任何工作目錄都找得到套件。
"""

import sys

if __name__ == "__main__":
    from session_dispatch.__main__ import main

    sys.exit(main())
