"""The forecast-first engine (liga_five_guys#162): data -> state -> forecast -> available -> decide -> plan -> board, under 600 lines. `src/corestage.py` runs it and writes the board; nothing here reads or writes the account, `reports/` or `store/`."""
import os

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
