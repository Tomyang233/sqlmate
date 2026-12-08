"""把 OLIST 城市列归一化为小写 ASCII 规范值。

只处理三个城市列，其余列和文件保持原样：
- olist_customers_dataset.csv -> customer_city
- olist_sellers_dataset.csv -> seller_city
- olist_geolocation_dataset.csv -> geolocation_city

输出写入 data/derived/，供数据库初始化 COPY 使用；data/raw/ 保持只读。
归一化后的值只含 a-z、0-9、空格、撇号、连字符，州代码不在本脚本处理范围。

运行：
    uv run python scripts/normalize_olist.py
"""

from __future__ import annotations

import argparse
import csv
import html
import re
import unicodedata
import urllib.parse
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
DERIVED_DIR = ROOT / "data" / "derived"

CITY_COLUMNS = {
    "olist_customers_dataset.csv": "customer_city",
    "olist_sellers_dataset.csv": "seller_city",
    "olist_geolocation_dataset.csv": "geolocation_city",
}

# 兼容字符必须在 NFKD 之前替换：U+00B4（´）在 NFKD 下会分解成空格 + 组合重音符，
# 若先分解再替换，d´oeste 会变成 d oeste，无法与 d'oeste 合并。
CHAR_MAP = str.maketrans(
    {
        "\u00a3": "",  # £ 乱码残留
        "\u00ba": "o",  # º
        "\u00b3": "o",  # ³
        "\u00b4": "'",  # ´
        "\u0060": "'",  # `
    }
)

# 少量无法用通用规则安全处理的值，只做整值精确映射，不做模糊匹配。
NORMALIZED_ALIASES: dict[str, str | None] = {
    "cidade": None,  # "* cidade" 无意义
    "maceiao": "maceio",  # maceia³
    "saopaulo": "sao paulo",  # sãopaulo 缺空格
    "sbc": "sao bernardo do campo",
    "sp": None,  # 州代码误填进城市列
}

CITY_PATTERN = re.compile(r"[a-z0-9' -]+")


@dataclass(frozen=True)
class FileStats:
    filename: str
    rows: int
    changed: int
    nulls: int
    distinct_before: int
    distinct_after: int


def normalize_city(value: str | None) -> str | None:
    """把单个城市名转成小写 ASCII 规范值；无意义值返回 None。"""
    if value is None:
        return None
    text = value.strip()
    if not text or "@" in text:
        return None

    text = urllib.parse.unquote(text)
    text = html.unescape(text)
    text = text.translate(CHAR_MAP)
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))

    # "城市, 州, 巴西" / "城市/州" / "城市 \ 城市" 只取第一段
    text = re.split(r"[,/\\]", text, maxsplit=1)[0]
    text = re.sub(r"\([^)]*\)", " ", text)
    text = re.sub(r"\bdistrito\b", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"[^A-Za-z0-9' -]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -'").lower()
    if not text:
        return None

    return NORMALIZED_ALIASES.get(text, text)


def normalize_csv(raw_path: Path, out_path: Path, column: str) -> FileStats:
    """读取一个 CSV，只归一化指定城市列，写出到 out_path。"""
    if not raw_path.exists():
        raise FileNotFoundError(f"原始文件不存在: {raw_path}")

    rows = changed = nulls = 0
    before: set[str] = set()
    after: set[str | None] = set()

    with raw_path.open("r", encoding="utf-8-sig", newline="") as src:
        reader = csv.DictReader(src)
        if reader.fieldnames is None or column not in reader.fieldnames:
            raise ValueError(f"{raw_path} 缺少列 {column!r}")

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with out_path.open("w", encoding="utf-8", newline="") as dst:
            writer = csv.DictWriter(dst, fieldnames=reader.fieldnames, lineterminator="\n")
            writer.writeheader()

            for row in reader:
                raw_value = row[column]
                normalized = normalize_city(raw_value)
                if normalized is not None and not CITY_PATTERN.fullmatch(normalized):
                    raise ValueError(
                        f"{raw_path.name} 第 {rows + 2} 行归一化结果非法: "
                        f"{raw_value!r} -> {normalized!r}"
                    )

                before.add(raw_value)
                after.add(normalized)
                if normalized != raw_value:
                    changed += 1
                if normalized is None:
                    nulls += 1

                row[column] = normalized or ""
                writer.writerow(row)
                rows += 1

    return FileStats(
        filename=raw_path.name,
        rows=rows,
        changed=changed,
        nulls=nulls,
        distinct_before=len(before),
        distinct_after=len(after),
    )


def normalize_all(raw_dir: Path, out_dir: Path) -> list[FileStats]:
    out_dir.mkdir(parents=True, exist_ok=True)
    return [
        normalize_csv(raw_dir / filename, out_dir / filename, column)
        for filename, column in CITY_COLUMNS.items()
    ]


def _print_stats(stats: Iterable[FileStats]) -> None:
    for item in stats:
        print(
            f"{item.filename}: rows={item.rows} changed={item.changed} "
            f"nulls={item.nulls} distinct={item.distinct_before}->{item.distinct_after}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="归一化 OLIST 城市列到小写 ASCII")
    parser.add_argument("--raw-dir", type=Path, default=RAW_DIR, help="原始 CSV 目录")
    parser.add_argument("--out-dir", type=Path, default=DERIVED_DIR, help="派生 CSV 输出目录")
    args = parser.parse_args(argv)

    stats = normalize_all(args.raw_dir, args.out_dir)
    _print_stats(stats)
    print(f"输出目录: {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
