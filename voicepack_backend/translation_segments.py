"""Keep subtitle layout and list numbering outside the translation model."""
import re


_TIMING = re.compile(r"(?:\d+:)?\d\d:\d\d(?:[.,]\d+)?\s*-->")
_PREFIX = re.compile(
    r"\s*(?:"
    r"(?:\[\d+:\d\d(?:[.:]\d+)?\]\s*)+"  # LRC
    r"|[\[【(（]\d+[\]】)）]\s*"
    r"|\d+(?:[.)、．）:：](?!\d)\s*|\s+)"
    r"|[①-⑳]\s*"
    r")?"
    # Explicit speaker labels belong to the subtitle, not the sentence.
    r"(?:【[^】\n]{1,64}】|\[[^\]\n]{1,64}\]|[a-zA-Z\u3040-\u30ff\u3400-\u9fff][\w .-]{0,22}[：:](?!\d))?\s*"
)


class TranslationSegments:
    def __init__(self, text, retry_rows=None):
        pieces = re.split(r"(\r\n|\r|\n)", text)
        self.endings = pieces[1::2] + [""]
        self.rows = []
        self.requests = []
        if retry_rows is not None and (not isinstance(retry_rows, list) or len(retry_rows) != len(self.endings)):
            raise ValueError("原文行数已更改，请重新翻译。")
        for index, source in enumerate(pieces[::2]):
            key = str(index)
            prefix = _PREFIX.match(source)[0]
            content = source[len(prefix):].rstrip()
            suffix = source[len(prefix) + len(content):]
            stripped = source.strip()
            translate = bool(content and not stripped.isdecimal() and not _TIMING.match(stripped)
                             and not stripped.startswith("WEBVTT"))
            target = prefix + suffix if translate else source
            pending = translate
            if retry_rows is not None:
                old = retry_rows[index]
                if (not isinstance(old, dict) or old.get("id") != key or old.get("source") != source
                        or not isinstance(old.get("text"), str)):
                    raise ValueError(f"第 {index + 1} 行原文已变化，请重新翻译。")
                pending = translate and bool(old.get("error"))
                if translate and not pending:
                    target = old["text"]
                    if "\n" in target or "\r" in target or not target.startswith(prefix):
                        raise ValueError(f"请检查第 {index + 1} 行的译文编号和换行。")
            self.rows.append({"id": key, "line_index": index, "source": source, "prefix": prefix,
                              "suffix": suffix, "text": target, "error": "",
                              "translate": translate, "pending": pending})
            if pending:
                self.requests.append({"id": key, "text": content, "retry": retry_rows is not None})
        if not self.requests:
            raise ValueError("没有可重试的失败行。" if retry_rows is not None else "没有可翻译的正文。")
        self.pending = {item["id"] for item in self.requests}

    def accept(self, result):
        """A backend can report a result incrementally and also include it in its final reply."""
        key = result.get("id")
        if key not in self.pending:
            return None
        self.pending.remove(key)
        row = self.rows[int(key)]
        error = result.get("error") or ""
        body = " ".join((result.get("text") or "").splitlines()).strip()
        if not body and not error:
            error = "本地模型未返回译文。"
        text = row["prefix"] + ("" if error else body) + row["suffix"]
        self.rows[int(key)] = {**row, "text": text, "error": error, "pending": False}
        return self.rows[int(key)]

    def result(self):
        return {"rows": self.rows, "failed": sum(bool(row["error"]) for row in self.rows),
                "text": "".join(row["text"] + end for row, end in zip(self.rows, self.endings))}
