"""Content requests share a response contract in F7 and continuous conversation."""
import re
from datetime import date, datetime, timedelta


_STORY = r"(?:故事|童话|寓言)"
_FOLLOW = re.compile(r"(?:(?:那|嗯|好啊?|再|请)[，, ]*)?(?:后来呢?|然后呢?|接下来呢?|再然后呢?|接着(?:讲|说)|继续(?:讲|说)?|往下(?:讲|说))(?:吧|呀|啊|呢)?")
_LEAD = r"(?:(?:嗯|哎|那|请问|请|麻烦你?|能不能|能否|可以|可不可以|能|你|帮我|给我|替我|一下|来|再|想让你|我希望你|我想要?|我想请你|我要)[，, ]*)*"
_NONCONTENT = re.compile(r"^(?:我(?:想|要)|请|帮我|给我|麻烦你|你|能不能|可以|再)*(?:输入|听写|翻译|搜索|查找|找到|打开|关闭|播放|设置|发送|发给|提醒|记录)|"
                         r"(?:输[入进]|粘贴|填入).{0,8}(?:对话框|文本框|输入框)|^(?:我|你)?(?:别|不要|不用|不想|不需要)(?:再)?(?:你|给我)?(?:讲|说|听|编|写)|"
                         r"(?:算了|,|，)(?:先|还是)?(?:别|不用|不要)(?:再)?(?:写|编|讲)(?:了|吧)?$|"
                         r"^(?:他说|她说|有人说|[他她]让我|这句话)|(?:[“「].+[”」].*(?:什么意思|是什么指令))|"
                         r"^(?:你(?:会不会|会)|我想问你会不会)(?:自己|用中文)?讲故事(?:吗|么)?$|"
                         r"(?:你只会|你的功能|你有哪些能力)|(?:然后|接着|并且)(?:再|帮我|给我|把它|把这段话)*(?:打开|关闭|发送|输入|播放|设置)")
_PROMPTS = {
    "story":"你是中文微型小说作者。用约80字讲一个完整的小故事，直接描述主角遇到的事、转折和结局，不复述请求。题材没指定就自行选择。",
    "continue":"从上一段结尾接着写一个新的小事件，沿用同一主角，不重复已有句子，不复述要求。最后写出结局。约80字。",
    "explain":"用两句话解释，直接回答用户的问题，不超过60字。不确定就说明不确定。",
    "suggest":"请按用户要的数量给出具体可行的建议。每项用一个编号和一个短句；不用开场白、结束语和加粗符号，全文不超过120字。",
    "draft":"你代用户写成品，只输出可以直接使用的中文成稿。遵守指定的对象、语气、篇幅和排除项，不自行约定日期或时间。不重复指令，不表示已经发送。",
}
_PROMISE = re.compile(r"(?:你(?:可以)?(?:先)?选.{0,18}|.{0,12}(?:想听什么|你想听哪|请告诉我你想听|要哪种类型).{0,18}|"
                      r"(?:我(?:可以|会|来|马上|这就)?|让我们)(?:给你|为你|帮你|跟你)?(?:来|先)?(?:写|讲|解释|推荐|想|编|说|分享|开始).{0,18}|"
                      r"不用写[，, ]*直接给|这次没生成合适的回复.{0,12}|我没能及时组织好回复.{0,12})")


def content_request_kind(text, last_story=False):
    value = str(text or "").strip(" \r\n。！!？?，,")
    value = re.sub(r"^(?:我叫|我的(?:姓名|名字)(?:是|叫|为))[^，,。；;]{1,28}[，,。；;]\s*", "", value)
    if not value or _NONCONTENT.search(value):
        return ""
    if _FOLLOW.fullmatch(value):
        return "continue" if last_story else ""
    if re.match(_LEAD + r"(?:解释|讲解|说明一下|科普|说说.{0,20}(?:区别|原理))", value) or re.search(
            r"(?:有(?:什么|哪些)|的)(?:区别|不同)(?:吗|呢)?$", value):
        return "explain"
    # Require a directive/desire at a clause boundary, rather than a story word somewhere in a report.
    clauses = re.split(r"[，,。！？!?；;]", value)
    if any(re.match(_LEAD + rf"(?:随便|先|再)?(?:讲|编|写|说|来|听)(?!了|过|完|到|见|说过)[^。！？!?]{{0,65}}{_STORY}",
                    clause.strip()) for clause in clauses) and not re.search(
            r"(?:怎么|如何)(?:写|讲|编)|讲.{0,8}故事的(?:软件|方法|技巧)|讲.{0,8}故事的人|(?:电影|歌曲|专辑|文件|双击)|(?:一首|那首|这首|播放)《", value):
        return "story"
    if re.match(_LEAD + r"(?:想|给|出|列|提|推荐).{0,23}(?:建议|活动|方案|主意|点子|方法|做法)", value):
        return "suggest"
    if _leave_request(value) or re.match(_LEAD + r"(?:给[^，,。！？!?]{1,10})?(?:写|起草|草拟|拟|撰写)(?:一|几|个|条|份|封|点|句|段|首|下|个给|给|稿|文案|通知|致谢|感谢|邀|短|诗|申请|证明|说明)", value):
        return "draft"
    return ""


def content_request_prompt(kind):
    prompt = _PROMPTS.get(kind, "直接给出所需内容，不只答应要做，不虚构已执行的动作。")
    return prompt + (" 未给出的细节用不依赖它们的措辞，不写待填方框；要求一句就只写一句。" if kind == "draft" else "")


_TIME_BAN = re.compile(r"(?<!不是)(?<!不能)(?:不要|别|不必|不用|无需|不需要|禁止|避免|不得)"
                       r"(?:再|特意|直接|明确|刻意|给我|给)?(?:提(?:及|到|起)?|写(?:上|明|出|到)?|说(?:明|出)?|约(?:定)?|定(?:下)?|安排|注明|指定)"
                       r"(?:任何|具体(?:的)?|确切(?:的)?|明确(?:的)?|活动(?:的)?|见面(?:的)?|聚会(?:的)?|具体到)?"
                       r"(时间|日期|几点(?:钟)?|时刻|钟点)")
_CLOCK = (r"(?:凌晨|早晨|清晨|上午|中午|午后|下午|傍晚|晚上|夜里|晚间)|(?:\d{1,2}[:：][0-5]\d)|"
          r"(?:[零〇二两三四五六七八九十\d]{1,3}(?:点(?!子|儿|心|滴|缀|建议|想法|要求)|時|时整))|"
          r"(?:一点(?=钟|半|[零〇一二三四五六七八九十\d]+分|见|整|开[始会]|集[合中]))")
_CALENDAR = r"今天|明天|后天|今晚|今早|今晨|今夜|明晚|明早|周末|下(?:个)?(?:月|周|星期)|(?:周|星期|礼拜)[一二三四五六日天]|[\d一二三四五六七八九十]+月[\d一二三四五六七八九十]+[日号]?"
_TIMES = {"clock":re.compile(_CLOCK), "date":re.compile(_CALENDAR), "either":re.compile(r"(?:" + _CLOCK + "|" + _CALENDAR + ")")}
_NUMERALS = "零一二三四五六七八九十"
_ITEMS = re.compile(r"(至少|最多|不超过)?\s*([一二两三四五六七八九十]|10|[1-9])\s*(?:个|条|项|种)"
                    r"(?!半?小时|钟头|人|孩子|朋友|同事)[^，,。；;！？!?]{0,18}?(?:建议|活动|方案|主意|点子|方法|做法)")


def _requested_shape(kind, request, answer):
    if kind == "draft" and not re.search(r"模板|占位符|留空", request):
        if re.search(r"[【\[][^】\]\n]{0,18}(?:日期|时间|地点|主题|名称|名字|姓名|议题|链接)[^】\]\n]{0,12}[】\]]", answer):
            return False  # A template with missing fields isn't ready to send.
        if re.search(r"[【\[]\s*(?:具体|请填|请补充|填写|待填|在此)[^】\]\n]{1,40}[】\]]", answer):
            return False
        if re.search(r"(?:写|拟|来|给)(?:我)?一句", request) and sum(
                bool(s.strip(" \t\r\n”’")) for s in re.split(r"[。！？!?]+", answer)) > 1:
            return False
    if kind == "draft" and (ban := _TIME_BAN.search(request)):
        # A ban on *clock time* still permits a day. A time/date volunteered by the user
        # is not permission to repeat it after an explicit ban on mentioning any time.
        scope = "date" if ban[1] == "日期" else "clock" if ban[1] in {"几点","几点钟","钟点","时刻"} else "either"
        if _TIMES[scope].search(answer):
            return False
    if kind == "suggest" and (items := _ITEMS.search(request)):
        numeral = items[2].replace("两","二")
        n = int(numeral) if numeral.isdigit() else _NUMERALS.index(numeral)
        marks = list(re.finditer(r"(?:^|[\s，,。；;：:])(?:第)?([1-9]|10|[一二三四五六七八九十])(?:[.．、)）:：]|是)", answer))
        if marks:
            bodies = {answer[m.end():(marks[i+1].start() if i+1 < len(marks) else len(answer))].strip(" ，,。；;\n*")
                      for i,m in enumerate(marks)}
            count = min(len({m[1] for m in marks}),len({b for b in bodies if len(b) >= 2}))
        else:
            # For unnumbered speech count clear alternatives, not dependent commentary after commas.
            pieces = re.split(r"[；;\n、]|或(?:者)?(?:也)?(?:可以)?|也可以|还可以",answer)
            slots = re.findall(r"(?:(?:周|星期|礼拜)[一二三四五六日天]|上午|下午|早上|晚上)([^，,。；;\n]{2,})", answer)
            count = max(len({p.strip(" ，,。") for p in pieces if len(p.strip(" ，,。")) >= 2}),
                        len({s for s in slots if not re.match(r"(?:再|就)?(?:继续|接着|同样|照旧|也一样)", s)}))
        return count >= n if items[1] == "至少" else count <= n if items[1] in {"最多","不超过"} else count == n
    return True


class LocalDocument(str):
    """Full body is for local display only; TTS may be a remote service."""
    spoken = "文书已放到结果区，请查看。"


def locally_sign_document(body, suffix=""):
    return LocalDocument(str(body).rstrip() + ("\n" + suffix if suffix else ""))


def _civil_day(today):
    return today.date() if isinstance(today, datetime) else today


def _dated(day):
    return f"{day.year}年{day.month}月{day.day}日（星期{'一二三四五六日'[day.weekday()]}）"


def document_prompt_context(today, signer=""):
    # Never interpolate the signature, including when passed a lazy private-field getter.
    return f"本机今天是{_dated(_civil_day(today))}。只有文书确实需要时才写日期，不猜事件日期或落款姓名。"


_LEAVE = r"(?:请假条|(?:请|休)(?:病|事|年)?假申请(?:书|单)?)"
_AGENCY = r"(?:(?:代|替|帮|为|给)(?!我(?:自己)?(?:写|拟|起草))(?P<other>[^，,。；;]{1,12}?)|以[^，,。；;]{1,18}?名义)"
_LEAVE_ACTION = re.compile(rf"(?:^|[，,。；;])\s*(?:今天|现在)?{_LEAD}(?:{_AGENCY})?(?:代写|写|拟|草拟|起草|生成|制作|打|出|来)"
                           rf"(?:(?!邮件|消息|短信|评价|关于|[，,。；;!?！？]).){{0,35}}?{_LEAVE}")
_NO_SIGN = re.compile(r"(?:别|不要|不用|无需|不要再|不必|不能|不需要)(?:写(?:上|我的)?|加(?:上)?|显示|使用|带上|用|填)?(?:我的)?(?:真实)?(?:姓名|名字|签名|署名|签字|落款)|匿名|(?:签名|姓名|名字|署名|落款)(?:请)?(?:留空|空着|不填|先不填)")
_IDENTITY = r"[\u3400-\u9fffA-Za-z][\u3400-\u9fffA-Za-z·•.\- ]{0,27}"
_SIGN_VALUE = re.compile(rf"(?:署名|签名|申请人(?:姓名)?|落款(?:姓名)?)(?:为|是|叫|填(?:写)?|写(?:上|为)?|用|签作|：|:)\s*[「“‘]?({_IDENTITY})[」”’]?(?=$|[，,。！？!?；;\n])")
_NAME_VALUE = re.compile(rf"(?:我的(?:真实)?(?:名字|姓名)(?:是|叫|为)|我叫)\s*[「“‘]?({_IDENTITY})[」”’]?(?=$|[，,。！？!?；;\n])")
_IN_NAME = re.compile(rf"以[「“‘]?({_IDENTITY}?)[」”’]?的?名义")
_SIGN_INSTRUCTION = re.compile(r"(?:请|记得|要)?(?:用|把|带上|加上|附上|签上|写上|填上|填入|写入)(?:我(?:的)?|本人)(?:真实)?(?:姓名|名字|签名)(?:来?署名|写(?:在|到)(?:最后|末尾|落款)|落款)?|"
                               r"(?:署名|签名|落款)(?:用|写|填上?)(?:我(?:的)?|本人)(?:姓名|名字)|(?:请|要|需要)(?:署名|签名)")


def _leave_request(text):
    return bool(not _NONCONTENT.search(text) and not re.search(r"怎么写|如何写|是什么|怎么填|举例说明什么是", text)
                and (_LEAVE_ACTION.search(text) or re.fullmatch(rf"{_LEAVE}(?:[吧呀呗])?", text)))


def _name(value):
    value = str(value or "").strip()
    return value if re.fullmatch(_IDENTITY, value) and not re.search(
        r"^(?:我的?|自己|同事|孩子|朋友|本人|名字|姓名|日期|时间|不要|今天|明天|后天|星期|下周|待填|待定|签名|落款)|请假|帮我|然后|不要|申请人|帮他", value) else ""


def _signature(text, signer, automatic):
    """Strip explicit personal identifiers locally before any model or provider call."""
    found = []
    def take(match):
        name = _name(match[1])
        if name:
            found.append(name)
            return ""
        return match[0]
    delegated = bool(re.search(r"(?:帮|替|为|给)(?!我|自己)[^，,。；;]{1,12}?(?:写|起草|拟)|(?:帮|替)(?:同事|孩子|朋友|同学|别人|他|她)", text))
    clean = _IN_NAME.sub(take, _SIGN_VALUE.sub(take, text))
    clean = _NAME_VALUE.sub((lambda m:"") if delegated else take, clean)
    requested = bool(_SIGN_INSTRUCTION.search(clean))
    clean = _SIGN_INSTRUCTION.sub("", clean)
    if _NO_SIGN.search(text):
        return clean, ""
    if found:
        return clean, found[0]
    if (automatic or requested) and not delegated and not re.search(r"署名|签名|以.{1,15}名义", clean):
        try:
            return clean, _name(signer() if callable(signer) else signer)
        except (OSError, RuntimeError, ValueError):
            return clean, ""
    return clean, ""


def document_signature_plan(text, signer=""):
    text = str(text or "")
    if content_request_kind(text) != "draft":
        return text, ""
    clean, name = _signature(text, signer, False)
    # Unrecognized naming instructions do not leave the device.
    without_ban = _NO_SIGN.sub("", clean)
    if re.search(r"署名|签名|实名|申请人(?:姓名)?[为是：:]|我叫|我的(?:名字|姓名)(?:是|叫|为)", without_ban):
        return "", ""
    return clean.strip(" ，,。"), f"署名：{name}" if name else ""


_WEEK = r"(?:(?:下下|下|本|这|上(?:上)?)?(?:星期|礼拜|周)[一二三四五六日天]|(?:下下|下|本|这|上(?:上)?)(?:星期|礼拜|周))"
_SPAN = re.compile(r"(?:半|[一二两三四五六七八九十\d]+)\s*(?:天半|天|(?:个)?小时)")
_PART = re.compile(r"^(凌晨|早上|上午|中午|下午|晚上|全天|早晨|傍晚)")


def _week_range(token, anchor, after=None):
    weekdays = "一二三四五六日"
    start = anchor - timedelta(days=anchor.weekday())
    shift = 2 if token.startswith("下下") else -2 if token.startswith("上上") else (
        1 if token.startswith("下") else -1 if token.startswith("上") else 0)
    start += timedelta(days=7*shift)
    day = token[-1].replace("天","日")
    if day not in weekdays:
        return f"{token}（{_dated(start)}至{_dated(start + timedelta(days=6))}，具体请假日期待确认）", None
    when = start + timedelta(days=weekdays.index(day))
    if token.startswith(("周","礼拜","星期")):
        lower = after or anchor
        when = lower + timedelta(days=(weekdays.index(day) - lower.weekday()) % 7)
    return _dated(when), when


def render_requested_document(request, *, today, signer=""):
    text = str(request or "").strip(" \t，,。！？!?")
    if not _leave_request(text):
        return None
    from core.steward_calendar import CALENDAR_EXPRESSION, resolve_calendar_day
    anchor = _civil_day(today)
    clean, name = _signature(text, signer, True)
    signed = _dated(anchor)
    groups = []  # Candidate date groups, ranked by explicit connection with the leave rather than mention order.
    last = None
    for match in re.finditer(rf"{_WEEK}|{CALENDAR_EXPRESSION}", clean):
        token, left, right = match.group(), clean[:match.start()], clean[match.end():]
        is_signature = re.search(r"(?:落款|签发|签署|填写|申请)(?:日期|时间)(?:写(?:为)?|用|为|是|定为|[:：])?$|落款(?:写|用|是|为)$", left)
        is_signature = bool(is_signature or re.match(r"(?:作为|当作|为)(?:签发|落款)日期", right))
        if not is_signature and re.match(r"(?:请|麻烦|帮|给|替)?(?:我)?(?:写|出具|起草)", right):
            continue  # When asked to write is not the day being requested off.
        left_clause = re.split(r"[，,；;。！？!?]",left)[-1]
        right_clause = re.split(r"[，,；;。！？!?]",right)[0]
        if re.search(r"不是|不(?:是|用|要)写|不要用|别用", left_clause[-5:]) or re.match(r"(?:不是|不打算|不需要|不想)请",right_clause):
            continue
        if last and re.fullmatch(r"\s*[（(，,]?\s*", clean[last[0]:match.start()]) and token.startswith(("星期","周","礼拜")):
            continue  # Derive weekday from the actual date, don't trust dictated weekday labels.
        try:
            if re.fullmatch(_WEEK, token):
                previous = last[1] if last and re.search(r"到|至",clean[last[0]:match.start()]) else None
                formatted, when = _week_range(token, anchor, previous)
            else:
                previous = last[1] if last and re.fullmatch(r"\s*(?:到|至|～|—)\s*", clean[last[0]:match.start()]) else None
                # For an explicit range, "12月31日到1月2日" spans New Year, not a negative period.
                # Never roll a supplied year (historic examples stay historic).
                local_anchor = previous if previous and "年" not in token and re.search(r"月|[日号]$",token) else anchor
                when = resolve_calendar_day(token, today=local_anchor)
                if previous and when < previous and not re.search(r"年|^\d{4}[-/.]",token):
                    if "月" in token:
                        when = when.replace(year=previous.year+1)
                    elif re.fullmatch(r"[0-9一二三四五六七八九十]+[日号]",token):
                        future = previous.replace(day=28) + timedelta(days=4)
                        when = resolve_calendar_day(token,today=future)
                formatted = _dated(when)
            if is_signature:
                signed = formatted
            else:
                if part := _PART.match(right):
                    formatted += part[1]
                connected = last and re.fullmatch(r"(?:上午|下午|晚上|全天)?\s*(至|到|和|及|与|、|～|—)\s*", clean[last[0]:match.start()])
                explicit = (bool(re.search(r"(?:请假|休假|病假|假期)(?:日期|时间)?(?:定在|从|是|为|[:：])?$",left_clause)) or
                            bool(re.match(r"(?:上午|下午|全天|晚上|早上)?(?:的?请假条|[的想要]?请(?:半|一|两|三|\d|假|病假|事假)|休假)",right_clause)))
                if connected and groups:
                    groups[-1][0] += ("至" if connected[1] in {"到","至","～","—"} else "、") + formatted
                    groups[-1][1] |= explicit
                elif explicit or not (re.search(r"因为|由于|原因",left_clause) or re.match(r"(?:我|他|她)?(?:已经|刚刚|刚)?(?:去过?|看过|生病|发烧|看病|住院|做了|收到|发现)", right_clause)):
                    groups.append([formatted, explicit])
                else:
                    last = None
                    continue
                last = (match.end(), when)
        except (ValueError, OverflowError):
            if is_signature:
                signed = "待核对（日历中没有该日期）"
            else:
                groups.append(["待核对（日历中没有该日期）", True])
    definite = [text for text,strong in groups if strong]
    dates = definite or ([groups[0][0]] if len(groups)==1 else [])
    if re.search(r"哪(?:天|个|一天).{0,10}(?:好|合适|写)|(?:日期|时间)(?:不确定|没定|还没定)",clean):
        dates = []
    category = next((m[1] for m in re.finditer(r"(病假|事假|年假|探亲假|婚假|产假)",clean)
                     if not re.search(r"(?:不是|不要|不请|不想请|不写|别写)$",clean[:m.start()])), "请假")
    cause = re.search(r"(?:因为|由于|(?:^|[，,；;])因|原因(?:是|为|[:：]))([^，,。；;！？!?]{1,46})", clean)
    reason = re.split(r"(?:所以|需要请|申请|请(?:病|事|年)?假|想请|帮我写|给我写)", cause[1])[0].strip() if cause else ""
    if re.search(r"(?:别|不要|不用|无需)(?:写|提|说明)(?:具体)?原因",clean):
        reason = ""
    lengths = {m[0] for m in _SPAN.finditer(clean) if
               (re.search(r"(?:请(?:病|事|年)?假?|休假|假期|请假时长|时长)(?:共|为|是|[:：])?$",clean[:m.start()])
                or re.match(r"(?:的)?假",clean[m.end():]))
               and not re.search(r"不(?:是|要|用|请)(?:请假?)?$",clean[:m.start()])}
    pieces = ["请假条", "您好：", ("因" + reason + "，" if reason else "") +
              ("我申请请假。" if category == "请假" else f"我申请{category}。"),
              "请假日期：" + ("、".join(dates) or "待确认") + "。"]
    if len(lengths) == 1:
        pieces.append("请假时长：" + next(iter(lengths)) + "。")
    pieces.append("敬请批准。")
    if name:
        pieces.append("申请人：" + name)
    if not re.search(r"(?:不写|别写|不要写|不用写|不需要)(?:落款|签发)?日期", clean):
        pieces.append("落款日期：" + signed)
    return LocalDocument("\n".join(pieces))


def content_reply_valid(kind, text, request=""):
    raw = str(text or "").strip()
    if not raw or raw.startswith(("{","<")):
        return False
    normalized = re.sub(r"^(?:(?:好的?|当然(?:可以)?|没问题)[，,。！!：: ]*)+", "", raw).rstrip(" ！!？?。")
    if not normalized or _PROMISE.fullmatch(normalized) or (request and normalized == str(request).strip(" ，,。！!？?")):
        return False
    if not _requested_shape(kind, str(request or ""), raw):
        return False
    if kind in {"story","continue"}:
        # A readiness promise followed by a question is not a narrative.
        parts = [p.strip() for p in re.split(r"[。！？!?]+", raw) if p.strip()]
        substantive = [p for p in parts if not _PROMISE.fullmatch(p.strip(" ，,：:"))]
        return sum(map(len,substantive)) >= 24 and bool(re.search(r"[。！？!?][”’」』]?$", raw))
    return True
