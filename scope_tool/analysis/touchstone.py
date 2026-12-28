"""Touchstone 1.1 雙埠讀取；僅取 S21，不處理完整雙埠失配。"""
from __future__ import annotations

from pathlib import Path
import tempfile

import numpy as np

from scope_tool.contracts import ScopeError

_UNITS = {"HZ": 1., "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}


def _options(words: list[str]) -> tuple[str, str]:
    """選項列欄位順序不限、可省略；Touchstone 預設 GHz S MA R 50。回傳（單位, 格式）。"""
    unit, fmt, items = "GHZ", "MA", iter(words)
    for w in items:
        if w in _UNITS:
            unit = w
        elif w in ("MA", "DB", "RI"):
            fmt = w
        elif w == "R":
            z = float(next(items, "nan"))
            if not np.isfinite(z) or z <= 0:
                raise ScopeError("S2P 參考阻抗須為正數。")
        elif w != "S":
            raise ScopeError(f"S2P 選項列不支援「{w}」（僅 S 參數）。")
    return unit, fmt


def read_s2p(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """回傳 Hz 頻率與複數 S21；選項列必須先於資料且只出現一次。"""
    try:
        option, tokens = None, []
        for line in Path(path).read_text(encoding="utf-8-sig", errors="replace").splitlines():
            line = line.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("#"):
                if option is not None or tokens:
                    raise ScopeError("S2P 選項列重複或晚於資料。")
                option = _options(line[1:].upper().split())
            else:
                if option is None:
                    raise ScopeError("S2P 缺少 # 選項列。")
                tokens.extend(line.split())
        if option is None or not tokens or len(tokens) % 9:
            raise ScopeError("S2P 缺少選項列、資料或每筆九欄不符。")
        data = np.array(tokens, dtype=float).reshape(-1, 9)
        with np.errstate(over="ignore", invalid="ignore"):
            f = data[:, 0] * _UNITS[option[0]]
            pairs = data[:, 1:].reshape(-1, 4, 2)
            a, b = pairs[:, :, 0], pairs[:, :, 1]
            s = a + 1j * b if option[1] == "RI" else (
                (10 ** (a / 20) if option[1] == "DB" else a) * np.exp(1j * np.deg2rad(b)))
        if (not np.all(np.isfinite(data)) or not np.all(np.isfinite(f))
                or not np.all(np.isfinite(s)) or f[0] < 0 or np.any(np.diff(f) <= 0)
                or (option[1] == "MA" and np.any(a < 0))):
            raise ScopeError("S2P 頻率須非負且嚴格遞增，資料須有限且幅度非負。")
        return f, s[:, 1]
    except (OSError, UnicodeError, ValueError, OverflowError) as exc:
        raise ScopeError(f"讀取 S2P 失敗：{exc}") from exc


def _write_s2p(path: Path, f: np.ndarray, s21: np.ndarray,
               fmt: str = "RI", unit: str = "HZ") -> None:
    """自檢用：其他三個參數故意不同，以檢查 11、21、12、22 欄序。"""
    rows = [f"# {unit} S {fmt} R 75 ! 參考阻抗\n"]
    for freq, h in zip(f, s21):
        values = [freq / _UNITS[unit]]
        for s in (.13 + .07j, h, .23 - .11j, -.17 + .03j):
            values.extend((s.real, s.imag) if fmt == "RI" else (
                abs(s) if fmt == "MA" else 20 * np.log10(abs(s)), np.angle(s, deg=True)))
        row = [f"{x:.17g}" for x in values]
        rows.append(" ".join(row[:5]) + " ! 跨列\n" + " ".join(row[5:]) + "\n")
    path.write_text("".join(rows), encoding="utf-8")


def _self_check() -> None:
    f = np.array([1e6, 3e6, 1e9])
    s = np.array([.7 + .1j, -.2 - .3j, .02 + .01j])
    error = 0.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "test.s2p"
        for fmt in ("MA", "DB", "RI"):
            for unit in ("HZ", "GHZ"):
                _write_s2p(path, f, s, fmt, unit)
                actual_f, actual_s = read_s2p(path)
                assert np.allclose(actual_f, f, rtol=1e-15, atol=0)
                error = max(error, float(np.max(abs(actual_s - s))))
        assert error <= 1e-9, error
        good = "1 0 0 1 0 0 0 0 0\n"
        # 儀器註解可能採 Latin-1；整列、選項列尾與資料列尾均須容錯。
        path.write_bytes(b"! 25\xb0C\n# Hz S RI R 50 ! 90\xb0\n" +
                         good.rstrip().encode() + b" ! 180\xb0\n")
        actual_f, actual_s = read_s2p(path)
        assert actual_f.tolist() == [1.] and actual_s.tolist() == [1 + 0j]
        for bad in (b"# Hz S RI R 50\n1 0 0 \xb0 0 0 0 0 0\n",
                    b"# Hz S RI R \xb0\n" + good.encode()):
            path.write_bytes(bad)
            try:
                read_s2p(path)
                raise AssertionError("資料與選項列的無效字元仍須拒絕")
            except ScopeError:
                pass
        for head in ("#", "# GHz S MA", "# R 75 MA S GHz"):
            path.write_text(head + "\n" + good)
            f1, s1 = read_s2p(path)
            assert f1[0] == 1e9 and s1[0] == 1
        path.write_text("# Hz Z RI R 50\n" + good)
        try:
            read_s2p(path)
            raise AssertionError("非 S 參數應丟 ScopeError")
        except ScopeError:
            pass
        for bad in (good, "# Hz S RI R 50\n1 0 0\n",
                    "# Hz S RI R 50\n" + good * 2,
                    "# Hz S RI R 50\n" + good.replace("1 0", "nan 0", 1)):
            path.write_text(bad)
            try:
                read_s2p(path)
                raise AssertionError("壞檔應丟 ScopeError")
            except ScopeError:
                pass
    print(f"格式 6 種 S21 最大誤差={error:.9g}；壞檔 ScopeError OK")
    print("analysis.touchstone self-check OK")


if __name__ == "__main__":
    _self_check()
