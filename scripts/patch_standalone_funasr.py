"""Move unused ARK/WPE imports to their call sites in the staged FunASR 1.0.27 wheel."""

from pathlib import Path


def defer_optional_funasr_imports(site_packages: Path) -> None:
    changes = (
        ("utils/load_utils.py", "import kaldiio", "        data_mat = kaldiio.load_mat("),
        ("datasets/large_datasets/dataset.py", "from kaldiio import ReadHelper", "                    ark_reader = ReadHelper("),
        ("models/eend/eend_ola_dataloader.py", "import kaldiio", "        speech = kaldiio.load_mat("),
        ("frontends/utils/dnn_wpe.py", "from pytorch_wpe import wpe_one_iteration", "            enhanced = wpe_one_iteration("),
    )
    for relative, statement, operation in changes:
        path = site_packages / "funasr" / relative
        source = path.read_text(encoding="utf-8")
        line = "\n" + statement + "\n"
        if source.count(line) != 1 or source.count(operation) != 1:
            raise ValueError(f"Unexpected FunASR 1.0.27 source in {relative}")
        indent = operation[:len(operation) - len(operation.lstrip())]
        source = source.replace(line, "\n").replace(operation, indent + statement + "\n" + operation)
        path.write_text(source, encoding="utf-8", newline="\n")
