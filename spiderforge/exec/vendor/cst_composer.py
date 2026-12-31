# -*- coding: utf-8 -*-
"""
-------------------------------------------------
File:          cst_composer.py
Description:   通用 CST 改写器（libcst 版），用法：
                   new_code = CstComposer(code)(config)
               与 ast 版 AstComposer 的区别：改完注释、空行、
               引号风格全部原样保留，因为 libcst 的树里连空白
               和注释都是节点。

               整个实现只有这一个类：没有同目录依赖，不 import 项目内任何东西，
               也不改 sys.path。要拿走就直接拷这个文件（唯一的外部依赖是 libcst）。
-------------------------------------------------
"""
import dataclasses
import re
import textwrap
import warnings

import libcst as cst  # pip install libcst == 1.9.0


class CstComposer:
    """
    config 结构::

        {
            "header": "顶部插入的代码（可选）",
            "hooks":  [ hook1, hook2, ... ],
            "strict": True,     # 可选，默认 True：配置写错直接报错
            "blank":  1,        # 可选，插入内容前补几个空行；不写则跟随上下文
        }

    hook 四种类型::

        {"type": "def",   "name": "main", "where": "before", "code": "..."}
        {"type": "line",  "match"/"contains"/"regex": ..., "where": "replace", "code": "..."}
        {"type": "stmt",  "var": "items", "methods": ["append"], "code": "..."}
        {"type": "value", "path": "config['delay']", "code": "1.7"}

    value hook 是唯一作用在**表达式**上的类型：把某个容器字面量里的一个值换掉。
    前三种的粒度都是一整条语句，够不到 `{'delay': 0.5}` 里面那一项。

    - `path` 用 Python 的访问语法写：`config['delay']` / `config['a']['b']` /
      `config['items'][0]` / `self.cfg['x']`。键写字符串还是数字由字面量决定，
      引号风格不敏感（`["delay"]` 和 `['delay']` 等价）。
    - `code` 是**一个表达式**，不是语句。
    - `where` 只能是 `replace`（默认就是它，可以不写）—— 换值没有别的动作。

    value hook 能改的只有**字面量**：`config = {'delay': 0.5}` 行，
    `config = build()` / `dict(delay=0.5)` 行不通，会按"没命中"报出来。
    也能直接命中下标赋值：`config['delay'] = 0.5` 同样被改。

    四种 hook 都可以加 `"nth"`：命中多处时只作用其中一处，
    `0` = 第一个、`1` = 第二个……，`-1`（默认）表示全部。

    where 六种: before / after / inside_start / inside_end / replace / decorate
    （value hook 只用 replace）
    """

    # ============ 配置常量（原 hook_common.py，两版各存一份） ============ #
    # 这一份和 ast 版里的那份必须保持一致：改一处记得改另一处，
    # 两边的 code_test.py 用同一批坏配置做行为对照，漂移会被测出来。

    HOOK_TYPES = ("def", "line", "stmt", "value")
    WHERE_VALUES = ("before", "after", "inside_start", "inside_end",
                    "replace", "decorate")
    DEF_ONLY_WHERE = ("inside_start", "inside_end", "decorate")

    # 合法的字段名。写错一个字母（srtict / contians）以前会被静默忽略，
    # 结果就是"配置看着对、什么都不发生"—— 所以 strict 下直接报未知字段。
    # strict 两层都有：config 级是全局开关，hook 级是单条覆盖，默认都是 True。
    HOOK_KEYS = frozenset({"type", "where", "code", "name", "match", "contains",
                           "regex", "var", "methods", "nth", "strict", "path"})
    CONFIG_KEYS = frozenset({"header", "hooks", "strict", "blank"})

    # 每种 hook 认哪些字段。用并集 HOOK_KEYS 只能挡住"字母写错"，
    # 把 name 写进 line hook、把 match 写进 def hook 照样能过，然后被静默忽略 ——
    # 和写错字母是同一种病，所以按类型分开认。
    HOOK_KEYS_BY_TYPE = {
        "def": frozenset({"type", "name", "where", "code", "nth", "strict"}),
        "line": frozenset({"type", "match", "contains", "regex", "where", "code",
                           "nth", "strict"}),
        "stmt": frozenset({"type", "var", "methods", "where", "code", "nth", "strict"}),
        "value": frozenset({"type", "path", "where", "code", "nth", "strict"}),
    }

    # shebang 或 PEP 263 编码声明：header 不能插到它们前面，
    # 否则 shebang 失效、编码声明不再位于前两行而被解释器忽略
    _HEADER_GUARD = re.compile(r"^#!|coding[:=]")

    # ============ CST 结构常量 ============ #

    _UNSET = object()   # 行文本"还没算过"的哨兵，和"算出来是 None"区分开

    # 复合语句：它们的“第一行”只是头部，body 是子内容。
    # 替换这类节点时只换头部，body 和格式不能动。
    # 注意 libcst 的异步函数也是 FunctionDef（靠 asynchronous 字段区分），没有单独的类。
    # TryStar 是 3.11 的 except*，漏了它 line hook 会静默不命中。
    COMPOUND_TYPES = tuple(t for t in (
        getattr(cst, name, None) for name in (
            "If", "For", "While", "With", "Try", "TryStar",
            "FunctionDef", "ClassDef", "Match",
        )
    ) if t is not None)

    # 带"块头"的语句：try/except*/finally、match/case，用来支持 line hook 命中块头行
    TRY_TYPES = tuple(t for t in (getattr(cst, "Try", None), getattr(cst, "TryStar", None))
                      if t is not None)
    MATCH_TYPES = tuple(t for t in (getattr(cst, "Match", None),) if t is not None)

    # 换头部时要保留的字段：子内容、空行、装饰器都归原节点。
    # 手写白名单，所以下面 _check_head_keep() 会核对：libcst 改了字段名要立刻炸出来。
    #
    # 注意这里只列"复合语句上真实存在"的字段（本文件末尾有校验兜着）。
    # type_comment 不在其中：当前 libcst 的 FunctionDef/ClassDef/If... 都没有这个字段，
    # 写进来是死的。哪天 libcst 给它加回来，运行期守卫也抓不到（它不是语句块），
    # 届时需要手动加回这一行 —— 代价是替换头部时丢掉 `# type:` 注释，不是语法问题。
    HEAD_KEEP = frozenset({
        "body", "orelse", "finalbody", "handlers", "cases",
        "leading_lines", "decorators",
    })

    # ============ 生命周期 ============ #

    def __init__(self, code: str):
        self.has_bom = code.startswith("\ufeff")
        if self.has_bom:
            code = code[1:]          # BOM 单独记着，输出时补回去
        self.code = code
        self.nl = self._detect_newline(code)
        self.module = cst.parse_module(code)
        self._hooks = []
        self._blank_override = None
        self._head_cache = {}      # 复合语句头部文本缓存，避免重复 codegen
        self._stmts_cache = {}     # hook code 的解析结果缓存，避免每命中一次解析一遍
        self._regex_cache = {}     # hook 的正则只编译一次
        self._hit_counts = {}      # hook id -> 命中次数（strict 查"没命中"/nth 越界）

    def __call__(self, config: dict) -> str:
        self._validate_config(config)

        self._hooks = config.get("hooks") or []
        self._blank_override = config.get("blank")
        strict = config.get("strict", True)
        # hooks 换了，缓存跟着清：既防陈旧数据，也防 id 复用串到别的对象上
        self._stmts_cache = {}
        self._head_cache = {}
        self._regex_cache = {}
        self._hit_counts = {}

        # strict 默认开启：宁可报错，也别静默不生效
        if strict:
            self._validate_config_keys(config)
            self._validate()
        else:
            # 非 strict 只忽略，不崩：脏配置在这里被滤掉，后面不用再判类型。
            # 「脏」包括缺必填字段、字段类型不对、type 不认识。
            self._hooks = [h for h in self._hooks if self._usable(h)]

        # code 必须能解析，否则插进去就是坏代码。这条不受 strict 影响。
        self._check_code()

        # ---------- 1. 逐层改写 body ---------- #
        body = self._walk(list(self.module.body), scope="")
        module = self.module.with_changes(body=tuple(body))

        # ---------- 2. 值级 hook ---------- #
        # 放在语句改写之后：「line 先把这行换掉、value 再改里面的值」才说得通。
        # 代价是 value hook 跟配置里写的顺序无关，永远最后生效（文档里已写明）。
        module = self._apply_value_hooks(module)

        # strict 下"一条都没命中"也算配置错误：静默不生效是最难查的一类问题
        self._report_missed(self._hooks, strict)
        result = module.code

        # ---------- 3. 顶部 header ---------- #
        if header := config.get("header"):
            result = self._insert_header(result, header, self.nl)

        return ("\ufeff" + result) if self.has_bom else result

    # ================= 0. 配置校验 ================= #

    @classmethod
    def _validate_config(cls, config) -> None:
        """校验 config 本体的形状；hook 内部的校验在 _validate 里。"""
        if not isinstance(config, dict):
            raise ValueError(f"config 必须是 dict，收到 {type(config).__name__}")

        hooks = config.get("hooks")
        if hooks is not None and not isinstance(hooks, (list, tuple)):
            raise ValueError(f"config.hooks 必须是 list，收到 {type(hooks).__name__}")

        header = config.get("header")
        if header is not None and not isinstance(header, str):
            raise ValueError(f"config.header 必须是 str，收到 {type(header).__name__}")
        if header and header.strip():
            # header 是原样拼到文件最前面的，语法不对就产出一份坏代码 ——
            # 和 hook 的 code 同等对待，这条不受 strict 影响
            try:
                cst.parse_module(textwrap.dedent(header) + "\n")
            except cst.ParserSyntaxError as exc:
                first = header.strip().splitlines()[0]
                raise ValueError(
                    f"config.header 不是合法语句：{first!r}\n{exc}") from exc

        blank = config.get("blank")
        if blank is not None:
            if isinstance(blank, bool) or not isinstance(blank, int):
                raise ValueError(f"config.blank 必须是 int，收到 {type(blank).__name__}")
            if blank < 0:
                raise ValueError(f"config.blank 不能为负，收到 {blank}")

        strict = config.get("strict")
        if strict is not None and not isinstance(strict, bool):
            raise ValueError(f"config.strict 必须是 True / False，收到 {strict!r}")

    @classmethod
    def _validate_config_keys(cls, config: dict) -> None:
        """config 顶层只认这四个字段，写错就被静默忽略 —— 所以要点名。"""
        unknown = {k for k in config if not str(k).startswith("_")} - cls.CONFIG_KEYS
        if not unknown:
            return
        hint = ""
        if misplaced := unknown & cls.HOOK_KEYS:
            hint = f"\n{sorted(misplaced)} 是 hook 里的字段，要写进 hooks 的某一项里"
        raise ValueError(f"config 有未知字段: {sorted(unknown)}；"
                         f"config 支持: {sorted(cls.CONFIG_KEYS)}{hint}")

    def _validate(self) -> None:
        """把配置错误挡在入口，而不是让 hook 静默失效。"""
        for i, hook in enumerate(self._hooks):
            at = f"hooks[{i}]"
            if not isinstance(hook, dict):
                raise ValueError(f"{at} 必须是 dict，收到 {type(hook).__name__}")

            kind = hook.get("type")
            if kind not in self.HOOK_TYPES:
                raise ValueError(f"{at}.type={kind!r} 非法，可选: {list(self.HOOK_TYPES)}")

            # 字段名按 hook 类型分开认，不只认并集：把 name 写进 line hook、
            # 把 match 写进 def hook，照样能过，然后被静默忽略 —— 和拼错字母同一种病。
            allowed = self.HOOK_KEYS_BY_TYPE[kind]
            unknown = {k for k in hook if not str(k).startswith("_")} - allowed
            if unknown:
                hint = ""
                if misplaced := unknown & self.CONFIG_KEYS:
                    hint = (f"\n{sorted(misplaced)} 是 config 顶层字段，"
                            f"要写在 config 里、不是塞进 hook 里")
                raise ValueError(f"{at} 有未知字段: {sorted(unknown)}；"
                                 f"{kind} hook 支持: {sorted(allowed)}{hint}")

            if bad := self._bad_field(hook):
                raise ValueError(f"{at}.{bad}")

            where = self._where(hook)
            if where not in self.WHERE_VALUES:
                raise ValueError(f"{at}.where={where!r} 非法，可选: {list(self.WHERE_VALUES)}")

            if where in self.DEF_ONLY_WHERE and kind != "def":
                raise ValueError(f"{at}.where={where!r} 只能用于 def hook")

            if kind == "value" and where != "replace":
                raise ValueError(f"{at}.where={where!r} 不能用于 value hook，"
                                 f"换值只有 replace 一种动作")

            if not hook.get("code"):
                raise ValueError(f"{at}.code 不能为空")

            if kind == "def" and not hook.get("name"):
                raise ValueError(f"{at} 是 def hook，必须给 name")
            if kind == "line" and not (hook.get("match") or hook.get("contains")
                                       or hook.get("regex")):
                raise ValueError(f"{at} 是 line hook，match/contains/regex 至少给一个")
            if kind == "stmt" and not hook.get("var"):
                raise ValueError(f"{at} 是 stmt hook，必须给 var")
            if kind == "value":
                path = hook.get("path")
                if not path:
                    raise ValueError(f"{at} 是 value hook，必须给 path"
                                     f"（如 \"config['delay']\"）")
                if self._norm_path_text(path) is None:
                    raise ValueError(
                        f"{at}.path={path!r} 不是一个可定位的路径；"
                        f"只支持 名字 / 属性 / 下标 串起来的形式，"
                        f"如 \"config['delay']\"、\"self.cfg['a'][0]\"")

            # nth：选第几次命中，-1 表示全部（默认）
            nth = hook.get("nth")
            if nth is not None and (isinstance(nth, bool) or not isinstance(nth, int)
                                    or nth < -1):
                raise ValueError(
                    f"{at}.nth 必须是 -1（全部）或 >= 0 的整数，收到 {nth!r}")

            # strict：这条 hook 允不允许不命中，默认 True（必须命中）
            hook_strict = hook.get("strict")
            if hook_strict is not None and not isinstance(hook_strict, bool):
                raise ValueError(f"{at}.strict 必须是 True / False，收到 {hook_strict!r}")

    @classmethod
    def _bad_field(cls, hook: dict) -> str:
        """字段类型不合法时返回一句人话（以字段名开头），全合法返回空串。

        strict 下 _validate 拿它抛 ValueError；非 strict 下 _usable 拿它跳过 ——
        两处共用一份判断，免得"宽松模式"漏掉某一种类型错误又崩在半路上。
        """
        for key in ("code", "match", "regex", "name", "var", "path"):
            val = hook.get(key)
            if val is not None and not isinstance(val, str):
                return f"{key} 必须是 str，收到 {type(val).__name__}"
        for key in ("contains", "methods"):
            val = hook.get(key)
            if val is None:
                continue
            if not isinstance(val, (str, list, tuple)):
                return f"{key} 必须是 str 或 list，收到 {type(val).__name__}"
            if not isinstance(val, str) and not all(isinstance(x, str) for x in val):
                return f"{key} 里的每一项都必须是 str"
        if hook.get("regex"):
            try:
                re.compile(hook["regex"])
            except re.error as exc:
                return f"regex 不是合法正则：{exc}"
        return ""

    @classmethod
    def _usable(cls, hook) -> bool:
        """非 strict 下这条 hook 还能不能跑。跑不了就整条跳过，不报也不崩。

        判的是"缺件"和"写坏"，不是"没命中" —— 没命中仍然会 warn，
        那是两回事：前者是配置错了，后者是目标代码不匹配。
        """
        if not isinstance(hook, dict) or hook.get("type") not in cls.HOOK_TYPES:
            return False
        kind = hook["type"]
        if not hook.get("code"):
            return False
        if kind == "line" and not (hook.get("match") or hook.get("contains")
                                   or hook.get("regex")):
            return False
        if need := {"def": "name", "stmt": "var", "value": "path"}.get(kind):
            if not hook.get(need):
                return False
        return not cls._bad_field(hook)

    @staticmethod
    def _nth(hook: dict) -> int:
        """hook 的 nth：-1（默认）表示全部，>= 0 表示只要第 nth 次命中（0 基）。"""
        nth = hook.get("nth")
        return -1 if nth is None else nth

    @staticmethod
    def _where(hook: dict) -> str:
        """hook 的 where：value 默认 replace（换值是唯一动作），其余默认 after。"""
        default = "replace" if hook.get("type") == "value" else "after"
        return hook.get("where", default)

    def _take(self, hook: dict) -> bool:
        """登记一次命中，并判断这一次要不要真正应用。

        命中计数只有这一个入口，所以 nth 的序号就是"第几次命中"。
        """
        key = id(hook)
        index = self._hit_counts.get(key, 0)
        self._hit_counts[key] = index + 1
        nth = self._nth(hook)
        return nth == -1 or nth == index

    def _check_code(self) -> None:
        """校验每个 hook 的 code 能解析，避免坏代码被原样拼进结果。

        和 ast 版保持一致：这条不受 strict 影响，因为坏 code 一定产出坏代码。
        """
        for i, hook in enumerate(self._hooks):
            if not isinstance(hook, dict):
                continue
            code = hook.get("code")
            if not code:
                continue

            kind = hook.get("type")
            if kind == "value":
                # value 的 code 是**表达式**，而且要看放在"值"的位置合不合法，
                # 所以走和实际改写同一个解析入口，校验一次就够。
                try:
                    self._parse_value_expr(textwrap.dedent(code).strip())
                except ValueError as exc:
                    raise ValueError(f"hooks[{i}]: {exc}") from exc
                continue

            if kind == "def" and self._where(hook) == "decorate":
                # 装饰器也是表达式，`@a.b(c)` 单独拿去 parse_module 必然失败
                raw = code.strip().lstrip("@").strip()
                try:
                    cst.parse_expression(raw)
                except cst.ParserSyntaxError as exc:
                    raise ValueError(
                        f"hooks[{i}].code 不是合法表达式：{code!r}\n{exc}"
                    ) from exc
                continue

            text = textwrap.dedent(code).strip("\n") + "\n"
            try:
                cst.parse_module(text)
                continue
            except cst.ParserSyntaxError as exc:
                err = exc

            # replace 复合语句头部时 code 只有头部（如 "for _ in range(77):"），
            # 本身不完整是正常的 —— 补一个空 body 再验一次
            if text.rstrip().endswith(":"):
                try:
                    cst.parse_module(text + "    pass\n")
                    continue
                except cst.ParserSyntaxError:
                    pass

            raise ValueError(f"hooks[{i}].code 不是合法语句：{code!r}\n{err}") from err

    @classmethod
    def _describe(cls, hook: dict) -> str:
        """把 hook 的定位条件压成一行，报错时能一眼看出是哪条。"""
        kind = hook.get("type")
        if kind == "def":
            sel = f"name={hook.get('name')!r}"
        elif kind == "stmt":
            sel = f"var={hook.get('var')!r}"
            if hook.get("methods"):
                sel += f" methods={hook['methods']!r}"
        elif kind == "value":
            sel = f"path={hook.get('path')!r}"
        else:
            sel = " ".join(f"{k}={hook[k]!r}" for k in ("match", "contains", "regex")
                           if hook.get(k))
        text = f"type={kind} {sel} where={cls._where(hook)!r}"
        nth = cls._nth(hook)
        return text if nth == -1 else f"{text} nth={nth}"

    def _report_missed(self, hooks, strict: bool) -> None:
        """检查每条 hook 是不是真的生效了。

        两种"没生效"都算：一处都没命中、命中了但 nth 超出数量。

        `strict` 两层：config 级是全局开关，hook 级是单条覆盖，默认都是 True。
        所以一条 hook 的判定是：
        - 两边都 True（默认）→ 有问题的直接抛 ValueError
        - hook 自己写了 `"strict": False` → 这条允许不命中，**连警告都不出**
          （批量跑不同文件时本来就该安静）
        - 只有 config 写了 False → 全局宽松：不中断，但 warn 一句，别装死
        """
        problems = []
        for i, hook in enumerate(hooks):
            if hook.get("strict") is False:
                continue            # 这条自己声明了允许不命中
            count = self._hit_counts.get(id(hook), 0)
            nth = self._nth(hook)
            if count == 0:
                problems.append((hook, f"  hooks[{i}]  {self._describe(hook)}  —— 一处都没命中"))
            elif nth != -1 and nth >= count:
                problems.append((hook, f"  hooks[{i}]  {self._describe(hook)}  —— "
                                       f"只命中 {count} 处，nth={nth} 越界（nth 从 0 开始）"))
        if not problems:
            return

        lines = ["以下 hook 没能应用（定位没命中，或 nth 超出命中数量）:"]
        lines += [text for _, text in problems]
        # contains 是 AND：多写一个子串就是多一个"必须同时出现"的条件，
        # 有一个写成别字整条就废了 —— 这里最常见，单独提一句
        if any(h.get("type") == "line"
               and len(self._norm_contains(h.get("contains")) or ()) > 1
               for h, _ in problems):
            lines.append("提示：contains 是 AND 关系 —— 列了几个子串就要同时出现，"
                         "其中任何一个写成别字，整条都不命中")
        lines.append('确认目标代码里确实有这些位置；'
                     '同一份配置要批量跑不同文件时，设 "strict": False')
        msg = "\n".join(lines)
        if strict:
            raise ValueError(msg)
        warnings.warn(msg)

    # ================= 1. 递归遍历 ================= #

    def _walk(self, body: list, scope: str) -> list:
        """处理一层语句列表：先深处理每条语句，再在列表层面做 before/after/replace。"""
        result = []
        unset = self._UNSET          # 热路径：属性查找提到循环外

        for stmt in body:
            orig = stmt
            stmt = self._deep(stmt, scope)
            # 文件第一条语句前面不该凭空多出空行（和 ast 版行为对齐）
            at_file_start = bool(self.module.body) and orig is self.module.body[0]

            heads, tails = [], []          # 待插在 before / after 的语句
            inside_hits = []               # 命中 inside_start / inside_end 的 hook
            replaced = None                # replace 命中的 hook
            line_text = unset              # 行文本：惰性算一次，多个 line hook 共用

            for hook in self._hooks:
                # value hook 作用在表达式上，不参与语句层面的循环，
                # 由 _apply_value_hooks 单独跑一趟（见 __call__ 第 2 步）
                if hook.get("type") == "value":
                    continue
                where = self._where(hook)
                via_deco = via_head = False
                if hook.get("type") == "line":
                    # code_for_node 比较贵，每条语句只算一次，不随 hook 数翻倍
                    if line_text is unset:
                        line_text = self._line_text(stmt)
                    hit = line_text is not None and self._match_text(line_text, hook)
                    if not hit:
                        # 装饰器行不是独立语句，单独再比一次，
                        # 否则 `contains: ["@app.route"]` 在 cst 版会静默失效
                        hit = via_deco = self._match_decorators(stmt, hook)
                    if not hit:
                        # else: / except X: / finally: / case ...: 也不是语句
                        hit = via_head = self._match_block_head(stmt, hook)
                else:
                    hit = self._hit(stmt, hook, scope)
                if not hit:
                    continue
                if not self._take(hook):        # nth 选择：这次命中不是要的那一次
                    continue

                if via_deco and where == "replace":
                    warnings.warn("line hook 命中装饰器行时只支持 before/after，"
                                  "replace 已跳过")
                    continue
                if via_head:
                    if where != "after":
                        warnings.warn(f"line hook 命中 {where!r} 块头时只支持 after，已跳过")
                        continue
                    # 块头之后 = 整个语句之后：else/except/finally 都到语句末尾就结束了
                    where = "after"

                if where in ("inside_start", "inside_end"):
                    # 这两个要改 stmt 自己的 body，等这一层 hook 跑完再统一插，
                    # 免得和 replaced / decorate 打架
                    inside_hits.append(hook)
                    continue

                if where == "before":
                    new = self._stmts(hook)
                    # 插进来的是定义时，把原语句前面的空行让给它，
                    # 再给原语句补回空行，避免两段代码贴在一起
                    if new and isinstance(new[0], (cst.FunctionDef, cst.ClassDef)):
                        if hasattr(stmt, "leading_lines"):
                            if self._blank_override is not None:
                                # 用户指定了空行数，两边统一用它（文件开头不补前置空行）
                                lead = tuple(
                                    cst.EmptyLine(indent=False)
                                    for _ in range(0 if at_file_start
                                                   else self._blank_override)
                                )
                                new[0] = new[0].with_changes(leading_lines=lead)
                                stmt = stmt.with_changes(
                                    leading_lines=tuple(
                                        cst.EmptyLine(indent=False)
                                        for _ in range(self._blank_override)
                                    )
                                )
                            elif self._has_comment(stmt):
                                # 目标语句上方挂着注释，那注释是它的，不能被新代码抢走。
                                # 新代码自己用默认空行，目标语句的 leading_lines 原样不动。
                                new[0] = new[0].with_changes(
                                    leading_lines=tuple(
                                        cst.EmptyLine(indent=False)
                                        for _ in range(self._blank_default(scope))
                                    )
                                )
                            else:
                                # 只有空行：让给新来的，再给原语句补回默认空行
                                new[0] = new[0].with_changes(
                                    leading_lines=stmt.leading_lines
                                )
                                stmt = stmt.with_changes(
                                    leading_lines=tuple(
                                        cst.EmptyLine(indent=False)
                                        for _ in range(self._blank_default(scope))
                                    )
                                )
                    heads += new
                elif where == "after":
                    tails += self._stmts(hook, blank=self._blank_near(stmt, scope))
                elif where == "replace":
                    if replaced is None:
                        replaced = hook
                    else:
                        # 和 ast 版保持一致：先写的生效，后来的报 warning 而不是静默丢弃
                        warnings.warn("同一语句被多个 replace hook 命中，只有第一个生效")
                elif where == "decorate":
                    stmt = self._decorate(stmt, hook)

            if inside_hits and replaced is None:
                stmt = self._apply_inside(stmt, inside_hits, scope)

            result += heads
            if replaced is None:
                result.append(stmt)
            elif replaced.get("type") == "line" and isinstance(stmt, self.COMPOUND_TYPES):
                # line 是行级定位：命中的是复合语句头部，只换头部，
                # body / 空行 / 装饰器 / 行尾注释全部留给原节点
                result.append(self._replace_head(stmt, replaced))
            else:
                # def / stmt hook 的 replace 是整条替换 —— 新函数体必须生效，
                # 不能像 _replace_head 那样把 body 留在原节点里（那会静默丢弃 code）
                new = self._stmts(replaced)
                if new:
                    # 沿用原语句的空行，避免替换后排版塌陷
                    if hasattr(stmt, "leading_lines"):
                        new[0] = new[0].with_changes(leading_lines=stmt.leading_lines)
                    # 单行换单行时把行尾注释带过来（新代码自己写了注释就不覆盖）
                    if (len(new) == 1
                            and isinstance(new[0], cst.SimpleStatementLine)
                            and isinstance(stmt, cst.SimpleStatementLine)
                            and new[0].trailing_whitespace.comment is None):
                        new[0] = new[0].with_changes(
                            trailing_whitespace=stmt.trailing_whitespace
                        )
                result += new
            result += tails

        return result

    def _deep(self, stmt: cst.CSTNode, scope: str) -> cst.CSTNode:
        """递归处理节点自身的主 body 和所有其他语句块。

        这里不看节点类型，只看字段值的类型 —— 只要是 IndentedBlock 就递归。
        所以 if/for/while/with/try/except/else/finally/match-case 全都覆盖，
        Python 以后再加新的复合语句也不用改这里。
        """
        full = self._qualname(stmt, scope)
        updates = {}

        # 主 body：先递归改写子语句，inside_start / inside_end 由 _walk 那边统一插
        main = getattr(stmt, "body", None)
        if isinstance(main, cst.IndentedBlock):
            items = self._walk(list(main.body), full)
            updates["body"] = main.with_changes(body=tuple(items))

        # orelse / finalbody：可能是语句块（else / finally），也可能是个节点（elif）
        for name in ("orelse", "finalbody"):
            block = getattr(stmt, name, None)
            if isinstance(block, cst.IndentedBlock):
                updates[name] = block.with_changes(
                    body=tuple(self._walk(list(block.body), full))
                )
            elif isinstance(block, cst.CSTNode):
                updates[name] = self._deep(block, scope)

        # handlers / cases：节点列表，每个都自带 body
        for name in ("handlers", "cases"):
            seq = getattr(stmt, name, None) or ()
            if seq:
                updates[name] = tuple(self._deep(x, full) for x in seq)

        return stmt.with_changes(**updates) if updates else stmt

    def _apply_inside(self, stmt: cst.CSTNode, hooks: list, scope: str) -> cst.CSTNode:
        """把 already 选中的 inside_start / inside_end 语句插进 stmt 自己的 body。

        挪到这里（而不是递归进 body 时顺手做）是为了让"命中计数 + nth 选择"
        只有一个入口 —— 否则同一处命中会被数两次，nth 的序号就乱了。
        """
        main = getattr(stmt, "body", None)
        if not isinstance(main, cst.IndentedBlock):
            return stmt          # 单行定义（def f(): ...）没有缩进块，插不进去

        items = list(main.body)
        full = self._qualname(stmt, scope)
        for hook in hooks:
            if hook.get("where") == "inside_start":
                new = self._stmts(hook)
                # 不能插到 docstring 前面，否则它就不是 __doc__ 了
                if items and self._is_docstring(items[0]):
                    items = [items[0]] + new + items[1:]
                else:
                    items = new + items
            else:
                items = items + self._stmts(hook, blank=self._blank_default(full))

        return stmt.with_changes(body=main.with_changes(body=tuple(items)))

    # ================= 2. 规则匹配 ================= #

    def _hit(self, stmt: cst.CSTNode, hook: dict, scope: str) -> bool:
        """def / stmt 两类 hook 的命中判断；line hook 由调用方拿行文本单独处理。"""
        kind = hook.get("type")
        if kind == "def":
            return self._hit_def(stmt, hook, scope)
        if kind == "stmt":
            return self._hit_stmt(stmt, hook)
        return False

    @staticmethod
    def _hit_def(stmt: cst.CSTNode, hook: dict, scope: str) -> bool:
        if not isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
            return False
        want = hook.get("name") or ""
        own = stmt.name.value
        full = f"{scope}.{own}" if scope else own
        return want in (own, full)

    @staticmethod
    def _strip_leading_trivia(text: str) -> str:
        """去掉 code_for_node 带出来的前置空行/注释行。

        `code_for_node(节点)` 会把节点自己的 `leading_lines`（上方空行、注释）一起
        生成出来，所以「上一行有空行」的语句，文本会以 "\\n" 开头。直接取
        `splitlines()[0]` 就变成空串，line hook 永远匹配不到 —— 这个坑很隐蔽，
        因为空行在真实代码里到处都是。
        """
        lines = text.splitlines(keepends=True)
        i = 0
        while i < len(lines):
            s = lines[i].strip()
            if s and not s.startswith("#"):
                break
            i += 1
        return "".join(lines[i:])

    def _head_text(self, stmt: cst.CSTNode) -> str:
        """取复合语句的头部第一行。

        函数/类可能带装饰器，那时第一行是 @xxx，得跳过它找 def/class 那一行。
        code_for_node 要给整棵子树重新生成文本，比较贵，所以按节点缓存。
        """
        key = id(stmt)
        cached = self._head_cache.get(key)
        if cached is not None:
            return cached

        full = self._strip_leading_trivia(self.module.code_for_node(stmt))
        head = ""
        if full:
            for line in full.splitlines():
                if line.strip().startswith(("def ", "class ", "async def ")):
                    head = line
                    break
            else:
                head = full.splitlines()[0]
        self._head_cache[key] = head
        return head

    def _match_decorators(self, stmt: cst.CSTNode, hook: dict) -> bool:
        """line hook 也认装饰器行 —— 直接把 `@app.route` 当插入锚点很常见。

        装饰器不是语句节点，`line` 的常规匹配（按语句取文本）碰不到它，
        所以在每条语句上额外比一次它自己的装饰器。
        """
        for deco in getattr(stmt, "decorators", ()) or ():
            if self._match_text(self._strip_leading_trivia(
                    self.module.code_for_node(deco)), hook):
                return True
        return False

    def _first_line(self, node: cst.CSTNode) -> str:
        text = self._strip_leading_trivia(self.module.code_for_node(node))
        lines = text.splitlines()
        return lines[0] if lines else ""

    def _match_block_head(self, stmt: cst.CSTNode, hook: dict) -> bool:
        """line hook 也认 else: / except X: / finally: / case ...: 这些块头行。

        它们同样不是语句，但 `after` 命中时的语义很明确：块到语句末尾就结束了，
        所以等价于「整个语句之后」。before / replace 没法简单映射，会被拒掉。
        """
        if isinstance(stmt, (cst.If, cst.For, cst.While)):
            if isinstance(getattr(stmt, "orelse", None), cst.Else):
                return self._match_text("else:", hook)
            return False

        if isinstance(stmt, self.TRY_TYPES):
            for handler in stmt.handlers:
                if self._match_text(self._first_line(handler), hook):
                    return True
            if isinstance(stmt.orelse, cst.Else):
                return self._match_text("else:", hook)
            if stmt.finalbody is not None:
                return self._match_text("finally:", hook)
            return False

        if isinstance(stmt, self.MATCH_TYPES):
            return any(self._match_text(self._first_line(c), hook)
                       for c in stmt.cases)

        return False

    def _line_text(self, stmt: cst.CSTNode):
        """语句对应的整行文本：简单语句取 codegen，复合语句取头部；取不到返回 None。"""
        if isinstance(stmt, cst.SimpleStatementLine):
            # 去掉前置空行/注释，否则 `regex: "^x"` 这类锚定开头的规则会失效
            return self._strip_leading_trivia(self.module.code_for_node(stmt))
        if isinstance(stmt, self.COMPOUND_TYPES):
            return self._head_text(stmt)
        return None

    def _pattern(self, hook: dict):
        """hook 的正则只编译一次：每条语句都要 match 一遍，别反复走 re 的缓存。"""
        key = id(hook)
        if key not in self._regex_cache:
            raw = hook.get("regex")
            self._regex_cache[key] = re.compile(raw) if raw else None
        return self._regex_cache[key]

    def _match_text(self, text: str, hook: dict) -> bool:
        match = hook.get("match")
        contains = self._norm_contains(hook.get("contains"))
        pattern = self._pattern(hook)
        if not (match or contains or pattern):
            return False                     # 空规则不命中任何行

        if match is not None and text.strip() != match.strip():
            return False
        if contains is not None and any(k not in text for k in contains):
            return False
        if pattern is not None and not pattern.search(text):
            return False
        return True

    @staticmethod
    def _norm_contains(raw):
        """contains 少写方括号传成字符串时包成单元素，避免被按字符迭代。"""
        if raw is None:
            return None
        if isinstance(raw, str):
            return (raw,)
        return tuple(raw)

    def _hit_stmt(self, stmt: cst.CSTNode, hook: dict) -> bool:
        if not isinstance(stmt, cst.SimpleStatementLine):
            return False
        var = hook.get("var")
        if not var:
            return False
        # 只有显式列出方法名才匹配方法调用；不传 / [] / None 都等价
        methods = self._norm_methods(hook.get("methods"))

        for small in stmt.body:
            # 赋值：var = ...
            if isinstance(small, cst.Assign):
                if any(self._path_of(t.target) == var for t in small.targets):
                    return True
            # 带类型注解的赋值：var: T = ... / var: T（PEP 526 → AnnAssign）
            # 和 value hook 的 `leave_AnnAssign` 对齐：那边一直支持注解赋值，
            # 这里以前只认 Assign / AugAssign，导致「在 CONFIG: dict[...] = {...}
            # 后面插一行」永远命中不到，报错还是「一处都没命中」，很难查。
            elif isinstance(small, cst.AnnAssign):
                if self._path_of(small.target) == var:
                    return True
            # 增强赋值：var += ...
            elif isinstance(small, cst.AugAssign):
                if self._path_of(small.target) == var:
                    return True
            # 方法调用：var.append(...) / var.extend(...)
            elif isinstance(small, cst.Expr):
                call = small.value
                if (isinstance(call, cst.Call)
                        and isinstance(call.func, cst.Attribute)
                        and call.func.attr.value in methods
                        and self._path_of(call.func.value) == var):
                    return True
        return False

    @classmethod
    def _path_of(cls, node: cst.CSTNode) -> str:
        """把表达式写成点分路径。

        x        -> "x"
        self.x   -> "self.x"
        a[0]     -> "a"        （下标内容不参与，只认容器名）
        f().x    -> ""         （根不是名字，无法用点分路径表达）
        """
        if isinstance(node, cst.Name):
            return node.value
        if isinstance(node, cst.Attribute):
            base = cls._path_of(node.value)
            return f"{base}.{node.attr.value}" if base else ""
        if isinstance(node, cst.Subscript):
            return cls._path_of(node.value)
        return ""

    @staticmethod
    def _norm_methods(raw) -> tuple:
        """把 methods 规整成元组。

        不传、传 None、传 []、传 () 一律得到 ()，即「不匹配任何方法调用」。
        传字符串（少写了方括号）时包成单元素，避免退化成子串匹配。
        """
        if not raw:
            return ()
        if isinstance(raw, str):
            return (raw,)
        return tuple(raw)

    @staticmethod
    def _is_docstring(stmt: cst.CSTNode) -> bool:
        """判断是不是函数/类的 docstring 语句。"""
        if not isinstance(stmt, cst.SimpleStatementLine) or len(stmt.body) != 1:
            return False
        expr = stmt.body[0]
        return (isinstance(expr, cst.Expr)
                and isinstance(expr.value, (cst.SimpleString, cst.ConcatenatedString)))

    # ================= 2.5 值级改写（value hook） ================= #

    # 取表达式源码用的空模块：code_for_node 得挂在某个 Module 上，
    # 这里纯当工具用，不参与任何解析。
    _EMPTY_MODULE = cst.Module(body=())

    @classmethod
    def _const_step(cls, node):
        """把一个"下标里的项 / dict 的键"归一成路径步。

        常量取真值，所以 'delay' / "delay" / 'del\\u0061y' 都能对上；
        不是常量的退回源码文本，至少和同一写法的目标能比。
        """
        if isinstance(node, (cst.SimpleString, cst.Integer)):
            ev = node.evaluated_value
            return ("key", ev) if isinstance(ev, str) else ("index", ev)
        # -1 这种是 UnaryOperation，不是负数常量，单拎出来，
        # 否则 path 写负下标永远对不上（会退化成按文本比 "-1" vs "-1"，看着对、其实不比）
        if (isinstance(node, cst.UnaryOperation)
                and isinstance(node.operator, (cst.Minus, cst.Plus))
                and isinstance(node.expression, cst.Integer)):
            num = node.expression.evaluated_value
            return ("index", -num if isinstance(node.operator, cst.Minus) else num)
        if isinstance(node, cst.Name):
            return ("expr", node.value)
        text = cls._EMPTY_MODULE.code_for_node(node).strip()
        return ("expr", text) if text else None

    @classmethod
    def _norm_path(cls, node) -> tuple | None:
        """把表达式拆成路径步；拆不动（不是名字/属性/下标串起来的）返回 None。

        步的形式::

            ("name",  "config")    顶层名字
            ("attr",  "x")         属性
            ("key",   "delay")     字符串键
            ("index", 0)           整数下标
            ("expr",  "k")         非常量下标，按源码文本比
        """
        if isinstance(node, cst.Name):
            return (("name", node.value),)
        if isinstance(node, cst.Attribute):
            base = cls._norm_path(node.value)
            return None if base is None else base + (("attr", node.attr.value),)
        if isinstance(node, cst.Subscript):
            base = cls._norm_path(node.value)
            if base is None:
                return None
            steps = []
            for el in node.slice:
                if not isinstance(el.slice, cst.Index):
                    return None         # a[1:2] 是切片，不是"某个键"，定位不了
                step = cls._const_step(el.slice.value)
                if step is None:
                    return None
                steps.append(step)
            return base + tuple(steps)
        return None

    @classmethod
    def _norm_path_text(cls, path: str):
        """hook 里的 path 字符串 -> 路径步；写不成路径返回 None。"""
        try:
            expr = cst.parse_expression(path.strip())
        except cst.ParserSyntaxError:
            return None
        return cls._norm_path(expr)

    @classmethod
    def _norm_key(cls, node):
        """dict 字面量里某个键的归一化结果，用来和路径步比对。"""
        return None if node is None else cls._const_step(node)

    @classmethod
    def _parse_value_expr(cls, text: str):
        """把 code 解析成一个表达式；优先级在"值"的位置会出问题时补括号。

        坑在 `a, b`：它单独看是合法元组，塞进 `{'k': ...}` 里就成了
        `{'k': a, b}` —— 语法错误。所以拿一个 dict 值位当探针，
        探针不过就加括号重来。返回的节点带着 lpar/rpar，codegen 会补上括号。
        """
        probe = "_probe = {{None: {}}}\n"
        try:
            cst.parse_module(probe.format(text))
            return cst.parse_expression(text)
        except cst.ParserSyntaxError:
            pass

        wrapped = f"({text})"
        try:
            cst.parse_module(probe.format(wrapped))
        except cst.ParserSyntaxError as exc:
            raise ValueError(f"value hook 的 code 不是合法表达式：{text!r}\n{exc}") from exc
        return cst.parse_expression(wrapped)

    def _apply_value_hooks(self, module):
        """把 value hook 逐条作用到整棵树上，每条跑一趟自己的遍历。

        为什么不像语句 hook 那样一趟处理完：value 的命中点散在表达式树里，
        一趟之内同时维护多种定位条件的命中序号很难保证顺序，而 nth 恰恰
        依赖这个序号。hook 数通常个位数，多跑几趟换来的是
        "命中顺序 = 树的前序顺序" 这个能说清楚的语义。
        """
        for hook in self._hooks:
            if hook.get("type") != "value":
                continue
            steps = self._norm_path_text(hook.get("path") or "")
            if steps is None:           # _validate 已经挡过，这里只是兜底
                continue
            value = self._parse_value_expr(
                textwrap.dedent(hook.get("code") or "").strip())
            module = module.visit(_ValuePatcher(self, hook, steps, value))
        return module

    # ================= 3. 语句构造 ================= #

    def _stmts(self, hook: dict, blank: int = 0) -> list:
        """把 hook["code"] 解析成语句列表；blank 控制前面补几个空行。

        同一个 hook 可能命中几十处，解析结果按 hook 缓存，只解析一遍。
        """
        code = (hook.get("code") or "").strip("\n")
        if not code.strip():
            return []

        key = id(hook)
        stmts = self._stmts_cache.get(key)
        if stmts is None:
            text = textwrap.dedent(code) + "\n"
            try:
                stmts = list(cst.parse_module(text).body)
            except cst.ParserSyntaxError as exc:
                raise ValueError(f"hook 的 code 不是合法语句：{code!r}\n{exc}") from exc
            if not stmts:
                # 只有注释时解析结果为空 —— 注释不是语句，插不进去。
                # 出声提醒，别让人对着"什么都没变"查半天。
                warnings.warn(f"hook 的 code 只有注释、没有语句，cst 版无法插入：{code!r}")
            self._stmts_cache[key] = stmts

        stmts = list(stmts)      # 拷一份，调用方会改写 stmts[0]，不能污染缓存
        # 顶层函数/类前面补空行，避免贴在一起（indent=False 防止空行带尾随空格）
        if blank and stmts and isinstance(stmts[0], (cst.FunctionDef, cst.ClassDef)):
            if not stmts[0].leading_lines:
                stmts[0] = stmts[0].with_changes(
                    leading_lines=tuple(cst.EmptyLine(indent=False) for _ in range(blank))
                )
        return stmts

    def _replace_head(self, stmt: cst.CSTNode, hook: dict) -> cst.CSTNode:
        """用 hook 的 code 替换复合语句的头部，body / 空行 / 装饰器都不动。

        做法是反射搬字段：新节点的"非子内容"字段逐个搬过来，body 之类的保留原值。
        这样不用为每种语句维护一张字段表，Python 加新语法也不用改这里。
        """
        new = self._parse_head(hook)
        if new is None:
            raise ValueError(f"hooks 的 code 无法解析为语句：{hook.get('code')!r}")
        if type(new) is not type(stmt):
            raise ValueError(
                f"code 是 {type(new).__name__}，不能拿去替换 {type(stmt).__name__} 的头部"
            )

        changes = {}
        for field in dataclasses.fields(new):
            if field.name in self.HEAD_KEEP:
                continue
            value = getattr(new, field.name)
            if isinstance(value, cst.BaseSuite):
                # HEAD_KEEP 漏了新语法里的语句块字段 —— 再搬下去就成了"只换头部"
                # 却把 body 一起换掉，是静默出错。警告一次，别装作没看见。
                warnings.warn(
                    f"{type(new).__name__}.{field.name} 是语句块但不在 HEAD_KEEP 里，"
                    f"头部替换可能带进新 body")
            changes[field.name] = value
        return stmt.with_changes(**changes)

    @staticmethod
    def _parse_head(hook: dict):
        """把 code 解析成一条语句；只写了头部（以 : 结尾）时补个空 body 再解析。"""
        code = (hook.get("code") or "").strip("\n")
        if not code.strip():
            return None
        text = textwrap.dedent(code) + "\n"

        for candidate in (text, text + "    pass\n"):
            try:
                body = cst.parse_module(candidate).body
            except cst.ParserSyntaxError:
                continue
            if body:
                return body[0]
        return None

    @staticmethod
    def _decorate(stmt: cst.CSTNode, hook: dict) -> cst.CSTNode:
        if not isinstance(stmt, (cst.FunctionDef, cst.ClassDef)):
            return stmt
        raw = (hook.get("code") or "").strip().lstrip("@").strip()
        if not raw:
            return stmt
        deco = cst.Decorator(decorator=cst.parse_expression(raw))
        return stmt.with_changes(decorators=(*stmt.decorators, deco))

    @staticmethod
    def _qualname(stmt: cst.CSTNode, scope: str) -> str:
        own = getattr(getattr(stmt, "name", None), "value", None)
        return f"{scope}.{own}" if scope and own else (own or scope)

    def _blank_near(self, stmt: cst.CSTNode, scope: str) -> int:
        """插入内容前补几个空行：优先看目标语句原本用了几行，其次按层级取默认。"""
        if self._blank_override is not None:
            return self._blank_override
        near = len(getattr(stmt, "leading_lines", ()) or ())
        return near if near else self._blank_default(scope)

    @staticmethod
    def _has_comment(stmt: cst.CSTNode) -> bool:
        """目标语句上方是否挂着注释行（注释跟着谁走，是有语义的）。"""
        lines = getattr(stmt, "leading_lines", ()) or ()
        return any(el.comment is not None for el in lines)

    def _blank_default(self, scope: str) -> int:
        """顶层定义前空 2 行，类内部空 1 行。"""
        if self._blank_override is not None:
            return self._blank_override
        return 2 if not scope else 1

    # ================= 4. 文本工具 ================= #

    @staticmethod
    def _detect_newline(code: str) -> str:
        """猜源文件的主换行符，插入内容跟着它走，免得 CRLF 文件被掺进裸 \\n。"""
        crlf = code.count("\r\n")
        return "\r\n" if crlf and crlf * 2 > code.count("\n") else "\n"

    @classmethod
    def _insert_header(cls, code: str, header: str, nl: str = "\n") -> str:
        """把 header 插到代码顶部，与正文之间留一个空行。

        文件开头是 shebang（#!）或编码声明（# -*- coding: utf-8 -*-）时，
        header 垫在它们后面 —— 这两行必须留在最前面才有意义。
        """
        header = header.rstrip("\r\n").replace("\r\n", "\n").replace("\n", nl)

        keep = []
        for line in code.splitlines(keepends=True)[:2]:
            if cls._HEADER_GUARD.search(line.strip()):
                keep.append(line if line.endswith("\n") else line + nl)
            else:
                break

        prefix = "".join(keep)
        body = code[len(prefix):].lstrip("\r\n")
        if not body:
            return prefix + header + nl
        return prefix + header + nl * 3 + body


_NO_MATCH = object()    # "这条路走不到目标"，和"目标找到了但 nth 不要"区分开


class _ValuePatcher(cst.CSTTransformer):
    """把一条 value hook 作用到整棵树。

    只认赋值语句上的目标路径 —— 也就是说，能被定位的值必须是
    「赋给某个可点分描述的容器」的那一份：

        config = {'delay': 0.5}        # path="config['delay']"      ✅
        config['delay'] = 0.5          # path="config['delay']"      ✅
        self.cfg = {'delay': 0.5}      # path="self.cfg['delay']"    ✅
        run({'delay': 0.5})            # 没有赋值目标，定位不到      ❌

    这样一个边界换来的是路径语义干净：路径描述的是"从哪个名字走到哪个键"，
    不掺"表达式树第几个节点"这种一改代码就漂移的东西。
    """

    def __init__(self, composer, hook: dict, steps: tuple, value: cst.BaseExpression):
        self._c = composer
        self._hook = hook
        self._steps = steps
        self._value = value

    def _accept(self) -> bool:
        """登记一次命中，返回 nth 是否要真正应用。"""
        return self._c._take(self._hook)

    def _new_value(self, old):
        """用 hook 的表达式替换 old。

        old 自带的括号原样保留 —— 用户写 `{'k': (0.5)}` 是有理由的（比如行太长
        分段），换值不该顺手把它抹掉。新值自己已经有括号就不动，免得出双括号。
        这条也是和 ast 版对齐：那边只换区间内的字符，括号本来就在区间外。
        """
        value = self._value
        if not (hasattr(old, "lpar") and hasattr(value, "lpar")):
            return value
        if old.lpar and not value.lpar:
            return value.with_changes(lpar=old.lpar, rpar=old.rpar)
        return value

    # a = ...      a = b = ...
    def leave_Assign(self, original_node, updated_node):
        for target in updated_node.targets:
            new_value = self._patch(updated_node.value, target.target)
            if new_value is _NO_MATCH:
                continue
            return updated_node.with_changes(value=new_value)
        return updated_node

    # a: T = ...   （a: T 没有值，改不了）
    def leave_AnnAssign(self, original_node, updated_node):
        if updated_node.value is None:
            return updated_node
        new_value = self._patch(updated_node.value, updated_node.target)
        return updated_node if new_value is _NO_MATCH \
            else updated_node.with_changes(value=new_value)

    # ---------- 路径比对 ---------- #

    def _patch(self, value, target):
        """在一条赋值上尝试命中；命中返回新值，没命中返回 _NO_MATCH。"""
        target_steps = CstComposer._norm_path(target)
        if target_steps is None or len(target_steps) > len(self._steps):
            return _NO_MATCH
        if self._steps[:len(target_steps)] != target_steps:
            return _NO_MATCH

        rest = self._steps[len(target_steps):]
        if not rest:
            # 路径正好就是赋值目标本身：config['delay'] = 0.5 -> 换值
            return value if not self._accept() else self._new_value(value)
        return self._descend(value, rest)

    def _descend(self, node, steps):
        """按剩余路径在字面量里往下钻。

        每一步都要求节点是**字面量**（Dict / List / Tuple）—— 这是 value hook
        的能力边界，也是它敢保证"改完还是合法代码"的原因。
        """
        kind, want = steps[0]

        if kind == "index":
            if not isinstance(node, (cst.List, cst.Tuple)):
                return _NO_MATCH
            if isinstance(want, bool) or not isinstance(want, int):
                return _NO_MATCH
            items = list(node.elements)
            idx = want + len(items) if want < 0 else want
            if not 0 <= idx < len(items):
                return _NO_MATCH
            el = items[idx]
            if not isinstance(el, cst.Element):
                return _NO_MATCH        # 星号展开 [*x]，位置不可数
            if len(steps) == 1:
                if not self._accept():
                    return node
                items[idx] = el.with_changes(value=self._new_value(el.value))
            else:
                sub = self._descend(el.value, steps[1:])
                if sub is _NO_MATCH:
                    return _NO_MATCH
                items[idx] = el.with_changes(value=sub)
            return node.with_changes(elements=items)

        if isinstance(node, cst.Dict):
            for i, el in enumerate(node.elements):
                if CstComposer._norm_key(el.key) != (kind, want):
                    continue
                if len(steps) == 1:
                    if not self._accept():
                        return node
                    items = list(node.elements)
                    items[i] = el.with_changes(value=self._new_value(el.value))
                    return node.with_changes(elements=items)
                sub = self._descend(el.value, steps[1:])
                if sub is _NO_MATCH:
                    continue            # 同名键可能不止一个（含 **other 之后），接着找
                items = list(node.elements)
                items[i] = el.with_changes(value=sub)
                return node.with_changes(elements=items)
        return _NO_MATCH


def _check_head_keep() -> None:
    """核对 HEAD_KEEP 里的字段名：libcst 改名/删字段后会静默丢 body，必须立刻炸。

    这是一张手写白名单，唯一的防线就是这里。放在模块级，import 时就检查。
    """
    known = set()
    for node_type in CstComposer.COMPOUND_TYPES:
        known.update(f.name for f in dataclasses.fields(node_type))
    missing = CstComposer.HEAD_KEEP - known
    if missing:
        raise RuntimeError(
            f"HEAD_KEEP 里有 libcst 不支持（或已改名）的字段: {sorted(missing)}；"
            f"当前 libcst 的复合语句字段: {sorted(known)}"
        )


_check_head_keep()
