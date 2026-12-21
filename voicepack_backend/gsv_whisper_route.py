"""Read the Windows GSV Whisper entry's local directory and offline Hub route."""

import ast
import os
from pathlib import Path

from .application_paths import original_hf_environment


def _module(path):
    with path.open(encoding="utf-8-sig") as stream:
        source = stream.read(1024 * 1024 + 1)
    if len(source) > 1024 * 1024:
        raise ValueError(f"无法确认过大的路径配置文件：{path}")
    return ast.parse(source, filename=str(path))


def _definitions(nodes):
    return {target.id: node.value for node in nodes if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name)}


def _function(module, name):
    for fn in module.body:
        if isinstance(fn, ast.FunctionDef) and fn.name == name:
            return fn
    raise ValueError(f"未找到 {name} 入口")


def _value(node, names, env, depth=0):
    """Only interpret strings, f-strings and the path expressions in these adapters."""
    if depth > 24:
        raise ValueError("路径配置存在循环引用")
    def read(part):
        return _value(part, names, env, depth + 1)
    if isinstance(node, ast.Constant) and (node.value is None or isinstance(node.value, (str, int))):
        if isinstance(node.value, str) and len(node.value) > 32767:
            raise ValueError("路径表达式过长")
        return node.value
    if isinstance(node, ast.Name) and node.id in names:
        return read(names[node.id])
    if isinstance(node, ast.JoinedStr):
        parts = [read(v.value) if isinstance(v, ast.FormattedValue) else read(v) for v in node.values]
        if sum(map(len, parts)) > 32767:
            raise ValueError("路径表达式过长")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = read(node.left), read(node.right)
        if isinstance(left, str) and isinstance(right, str) and len(left) + len(right) <= 32767:
            return left + right
    if isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        for part in node.values:
            value = read(part)
            if value:
                return value
        return value
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        left, right = read(node.left), read(node.comparators[0])
        if isinstance(node.ops[0], ast.Eq):
            return left == right
        if isinstance(node.ops[0], ast.In):
            return left in right
    if isinstance(node, ast.Call) and not node.keywords:
        name = ast.unparse(node.func)
        if name in ("os.getenv", "os.environ.get") and len(node.args) in (1, 2):
            key = read(node.args[0])
            if key in env:
                return env[key]
            return read(node.args[1]) if len(node.args) == 2 else None
        if name == "os.path.join":
            return os.path.join(*(read(v) for v in node.args))
        if name == "os.path.expanduser" and len(node.args) == 1:
            return os.path.expanduser(read(node.args[0]))
        if name == "os.path.expandvars" and len(node.args) == 1:
            return os.path.expandvars(read(node.args[0]))
        if isinstance(node.func, ast.Attribute) and node.func.attr == "strip" and len(node.args) == 1:
            return read(node.func.value).strip(read(node.args[0]))
        if isinstance(node.func, ast.Attribute) and node.func.attr == "replace" and len(node.args) in (2, 3):
            value = read(node.func.value)
            old, new, *limit = (read(v) for v in node.args)
            if len(new) > len(old) and len(value) + value.count(old) * (len(new) - len(old)) > 32767:
                raise ValueError("路径表达式过长")
            return value.replace(old, new, *limit)
    raise ValueError("发行包使用了尚未适配的模型路径表达式")


def _native(root, value):
    if not value:
        raise ValueError("发行包未指定原生模型目录")
    path = (root / value).resolve()
    if not path.is_relative_to(root) or path == root:
        raise ValueError("原生模型目录位于所选发行包之外")
    return path


def _download_destinations(script, downloader, root, env, names):
    """Follow string assignments to snapshot_download and return, for large-v3 only.

    The network probe in some releases chooses a provider using try/except. Inspect
    both outcomes. No statement from the release is executed.
    """
    from .asr_models import WHISPER_REPO

    providers = {alias.asname or alias.name: node.module for node in script.body
                 if isinstance(node, ast.ImportFrom) and node.module in ("huggingface_hub", "modelscope")
                 for alias in node.names if alias.name == "snapshot_download"}
    pending = [(downloader.body, dict(names), None)]
    outcomes = {}
    budget = 512
    while pending:
        statements, bindings, transfer = pending.pop()
        while statements:
            budget -= 1
            if budget <= 0:
                raise ValueError("发行包下载路径的分支过多")
            node, *statements = statements
            if isinstance(node, ast.If):
                try:
                    branch = node.body if _value(node.test, bindings, env) else node.orelse
                except ValueError:
                    pending.append((node.orelse + statements, dict(bindings), transfer))
                    branch = node.body
                statements = branch + statements
            elif isinstance(node, ast.Try):
                for handler in node.handlers:
                    pending.append((handler.body + node.finalbody + statements, dict(bindings), transfer))
                statements = node.body + node.orelse + node.finalbody + statements
            elif isinstance(node, ast.For):
                # Only a constant retry count, for the same download call.
                count = node.iter
                if not (isinstance(count, ast.Call) and isinstance(count.func, ast.Name) and
                        count.func.id == "range" and len(count.args) == 1 and
                        isinstance(count.args[0], ast.Constant) and type(count.args[0].value) is int and
                        count.args[0].value > 0 and not node.orelse):
                    raise ValueError("无法确认下载循环的模型目标")
                statements = node.body + statements
            elif isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        try:
                            bindings[target.id] = ast.Constant(_value(node.value, bindings, env))
                        except (TypeError, ValueError):
                            bindings.pop(target.id, None)
            elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
                call = node.value
                func = call.func.id if isinstance(call.func, ast.Name) else ""
                if func in ("exit", "quit") or ast.unparse(call.func) == "sys.exit":
                    break
                if func in providers:
                    kwargs = {kw.arg: kw.value for kw in call.keywords}
                    repo = call.args[0] if call.args else kwargs.get("repo_id") or kwargs.get("model_id")
                    if None in kwargs or repo is None or "local_dir" not in kwargs:
                        raise ValueError("无法确认模型仓库或本地下载目录")
                    transfer = (providers[func], _value(repo, bindings, env),
                                _native(root, _value(kwargs["local_dir"], bindings, env)), kwargs, dict(bindings))
            elif isinstance(node, ast.Raise):
                break
            elif isinstance(node, ast.Return):
                if transfer:
                    provider, repo, target, kwargs, call_names = transfer
                    returned = _native(root, _value(node.value, bindings, env))
                    if provider == "huggingface_hub" and (target != returned or repo != WHISPER_REPO):
                        raise ValueError("HF 仓库或返回的 large-v3 目录与下载目标不符")
                    if provider == "modelscope" and not returned.is_relative_to(target):
                        raise ValueError("ModelScope 的返回目录与下载目录不符")
                    if provider in outcomes and outcomes[provider][0] != returned:
                        raise ValueError("同一来源返回了不同的模型目录")
                    outcomes[provider] = (returned, kwargs, call_names)
                break
    if "huggingface_hub" not in outcomes or set(outcomes) != set(providers.values()):
        raise ValueError("无法确认发行包各下载来源的模型返回目录")
    native, kwargs, call_names = outcomes["huggingface_hub"]
    if any(item[0] != native for item in outcomes.values()):
        raise ValueError("发行包各下载来源返回的 large-v3 目录不一致")
    return native, kwargs, call_names


def _hub_route(route, root, packages, env, kwargs, names, cache_arg):
    from .asr_models import WHISPER_REPO

    constants = packages / "huggingface_hub/constants.py"
    route["inputs"].append(constants)
    hf = _definitions(_module(constants).body)
    explicit = _value(kwargs[cache_arg], names, env) if cache_arg in kwargs else None
    if explicit is None:
        key = next(key for key in ("HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "default_cache_path") if key in hf)
        explicit = _value(hf[key], hf, env)
    if not explicit:
        raise ValueError("当前 Hugging Face 库未提供可用的缓存目录")
    revision = _value(kwargs["revision"], names, env) if "revision" in kwargs else None
    route.update(hub=(root / explicit).resolve(), repo=WHISPER_REPO,
                 revision=revision or _value(hf["DEFAULT_REVISION"], hf, env))


def whisper_route(root, python):
    """Resolve the selected release without importing its ASR, Torch, or WebUI."""
    from .asr_models import WHISPER_REPO

    root = Path(root).resolve()
    runtime = Path(python).parent
    if runtime.name.casefold() == "scripts":
        runtime = runtime.parent
    packages = runtime / "Lib/site-packages"
    entry = root / "tools/asr/fasterwhisper_asr.py"
    config = entry.with_name("config.py")
    inputs = [entry, config]
    route = {"native": None, "hub": None, "repo": None, "revision": None, "inputs": inputs, "detail": ""}
    try:
        script = _module(entry)
        fn = _function(script, "execute_asr")
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and ast.unparse(n.func) == "WhisperModel"]
        if len(calls) != 1 or not calls[0].args or ast.unparse(calls[0].args[0]) != "model_path":
            raise ValueError("无法确认 WhisperModel 接收的模型路径")
        call = calls[0]
        env = original_hf_environment()
        names = _definitions(script.body)
        names["model_size"] = ast.Constant("large-v3")
        if "model_path" in {arg.arg for arg in fn.args.args}:
            # snapshot_download specifies both the repository and its native destination.
            choices = _function(_module(config), "get_models")
            returned, = [n.value for n in choices.body if isinstance(n, ast.Return)]
            if isinstance(returned, ast.Name):
                returned = _definitions(choices.body)[returned.id]
            if "large-v3" not in ast.literal_eval(returned):
                raise ValueError("此发行包的识别选项中没有 large-v3")
            downloader = _function(script, "download_model")
            route["native"], kwargs, names = _download_destinations(script, downloader, root, env, names)
            _hub_route(route, root, packages, env, kwargs, names, "cache_dir")
            return route

        branch = next(n for n in fn.body if isinstance(n, ast.If) and ast.unparse(n.test) == "'-local' in model_size")
        check = _function(_module(config), "check_fw_local_models")
        available, = [n for n in ast.walk(check) if isinstance(n, ast.Call)
                      and ast.unparse(n.func) in ("os.path.exists", "os.path.isdir")]
        runner_dir = _native(root, _value(_definitions(branch.body)["model_path"], names, env))
        config_dir = _native(root, _value(available.args[0], {**names, "size": ast.Constant("large-v3")}, env))
        if config_dir != runner_dir or ast.unparse(_definitions(branch.orelse)["model_path"]) != "model_size":
            raise ValueError("模型列表与识别入口的 large-v3 路径不一致")
        route["native"] = runner_dir
        utils = packages / "faster_whisper/utils.py"
        inputs.append(utils)
        mapping = ast.literal_eval(_definitions(_module(utils).body)["_MODELS"])
        if mapping.get("large-v3") != WHISPER_REPO:
            raise ValueError("当前 Faster-Whisper 的 large-v3 别名未指向目标仓库")
        kwargs = {kw.arg: kw.value for kw in call.keywords}
        if None in kwargs or "files" in kwargs:
            raise ValueError("发行包覆盖了 WhisperModel 的模型来源")
        names.update(_definitions([n for n in fn.body if n.lineno < call.lineno]))
        _hub_route(route, root, packages, env, kwargs, names, "download_root")
    except (OSError, SyntaxError, UnicodeError, StopIteration, TypeError, ValueError, KeyError) as exc:
        route["detail"] = f"无法从 {entry} 确认 large-v3 路由：{str(exc) or '未识别的发行包入口'}"
    return route
