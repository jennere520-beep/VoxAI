"""Intent boundaries shared by voice, text and visible follow-up tasks."""
from dataclasses import dataclass
import re
import unicodedata


def plain(text):
    return unicodedata.normalize("NFKC", str(text or "")).strip(" \t，,。！？!?")


def non_action(text):
    text = plain(text)
    return bool(re.match(r"^我(?:可)?(?:不是(?:要|让)你|没(?:有)?让你|只是(?:问|想知道|想了解))", text)
                or re.match(r"^(?:请问|请|帮我|先|请你|麻烦你|我说过|我说|我没说|我的意思是|现在|\s)*"
                         r"(?:不要|不准|别(?!的)|不用|暂不|不想|没让|不是|如果|假如|例如|比如|"
                         r"为什么|为何|如何|怎么|怎样|什么是|只解释|只[讲说写]|解释|教我|告诉我怎么)", text)
                or re.search(r"(?:怎么|如何|怎样)(?:取消|删除|清空|移除|停止|打开|关闭|播放)", text))


def deletion_request(text):
    match = re.match(r"^(?:请|帮我|麻烦|先|我要|我想|\s)*(?:取消|删除|移除|清空)\s*(.+)", plain(text))
    if not match or non_action(text) or not re.search(r"日程|提醒|备忘|分组", match[1]):
        return ""
    return "memo" if re.search(r"备忘|分组", match[1]) else "schedule"


def new_task(text):
    text = plain(text)
    return bool(song_reference(text) or re.match(r"^(?:好的[，,]\s*|先取消[，,]\s*|改成[，,]?\s*|那就|请|帮我|麻烦|给我|先|我想|我要|\s)*"
                         r"(?:打开|启动|运行|关闭|退出|访问|查看|搜索|查找|找|翻译|设置|调整|记录|记个|添加|"
                         r"提醒我|删除|取消全部|清空|开始专注|倒计时|播放音乐|播放歌曲|播放电影|看电影|"
                         r"听(?:点|些)?(?:音乐|歌)|(?:放|来)(?:一)?首歌)", text)
                or re.search(r"(?:提醒我|提醒一下我).+|^(?:今天|明天|后天|周[一二三四五六日]).*(?:日程|天气)", text))


def is_cancel(text):
    return bool(re.fullmatch(r"(?:先|暂时)?(?:取消(?:本次|吧)?|算了|不用了?|不看了|不听了|不播了|停止本次)", plain(text)))


def playback_stop(text):
    """Complete imperative only. A quoted song, dictation, or question is not a transport key."""
    value = unicodedata.normalize("NFKC", str(text or "")).strip(" \t。！!.")
    match = re.fullmatch(r"(?:请|麻烦你|帮我|先|现在|给我|你){0,4}"
                         r"(?:(停止|暂停|停掉)(播放(?:音乐|歌曲)?|音乐|歌曲)|"
                         r"(?:把|将)(音乐|歌曲|播放)(停止|暂停|停掉|停一下))"
                         r"(?:一下|吧|了){0,2}", re.sub(r"[\s,，]+", "", value))
    if not match:
        return None
    op, subject = match[1] or match[4], match[2] or match[3]
    return ("pause" if op in {"暂停", "停一下"} else "stop", "" if subject == "播放" else "music")


@dataclass(frozen=True)
class MediaIntent:
    action: str
    target: str = ""
    artist: str = ""


def split_media_clauses(value, *, after_artist=False):
    """Pause punctuation separates clauses, except inside a quoted work name."""
    spans = []
    cursor = 0
    for quote in re.finditer(_QUOTED, value):
        spans.append((cursor, quote.start()))
        cursor = quote.end()
    spans.append((cursor, len(value)))
    boundary = r"[,，。；;！？!?]"
    if after_artist:
        boundary += r"|(?<=的歌)(?=(?:然后|接着|再|帮我|给我|请|就)?(?:来一首|放一首|播放|听一首))"
    points = [(m.start() + first, m.end() + first) for first, last in spans
              for m in re.finditer(boundary, value[first:last])]
    left = 0
    out = []
    for start, end in [*points, (len(value), len(value))]:
        if part := value[left:start].strip():
            out.append(part)
        left = end
    return out


STYLES = ("纯音乐", "轻音乐", "古典", "爵士", "摇滚", "民谣", "流行", "电子", "国风", "粤语", "华语", "英文",
          "钢琴", "放松", "助眠", "学习", "运动", "怀旧", "舒缓", "轻快", "安静", "节奏感强")

_QUOTED = r'[《「“"]([^《》「」“”"]{1,100})[》」”"]'
_DELEGATE = r"随便|随机|任意|都行|都可以|你(?:来|帮我)?(?:决定|选|挑)|听什么都|不知道听什么|没(?:有)?偏好|直接(?:播|放)|播(?:放)?就行"
_MUSIC_WORD = r"音乐|歌曲|听(?:点|些)?歌|放歌|[一几]首|哪首|[放播听]首|首歌|(?:听|放|播)[^,，。]{1,20}的歌"
_MUSIC_OPEN = (r"(?:我|咱们)?(?:现在)?(?:想要?|要)?(?:再)?(?:听|放|播(?:放)?|来)(?:一下|一点|一些|点|些|一首|首|几首)?"
               r"(?:背景音乐|音乐|歌曲|歌)?(?:听听|一下|就好|就行|吧|可以吗|行吗|好吗|吗)?")
_MUSIC_START = r"^(?:我|咱们)?(?:现在)?(?:想要?|要|就)?(?:听|放|播(?:放)?|来)"
_MUSIC_VETO = (r"(?:别|不要|不用|先不|暂不|不想|不必)(?:马上|直接|搜索|给我|帮我|再)?(?:播放|播|放|听)"
               r"|只(?:是问问|想问问|(?:想|需要)?(?:推荐|介绍|列出|看看))")
_CLAUSE_PREFIX = r"^(?:(?:麻烦你?|请你?|能不能|可不可以|可以|能|给我|帮我|那就|就|现在|那|先)\s*)+"
_SONG_VERB = r"(?:(?:我)?(?:想要?|要)\s*)?(?:听|播放|放|来)(?:一首|首|歌曲|音乐)?"
_FILM_CONTEXT = r"电影|影片|片子|片名|纪录片|电视剧|剧集|(?:主演|执导|导演|出演|演|拍)的|第[一二三四五六七八九十0-9]+集"
_LISTEN = r"(?:(?:我|咱们)?(?:现在)?(?:想要?|要|就)|我|咱们)?\s*听"
_RESTART = re.compile(rf"^(?:{_LISTEN}(?:\s*(?:点|些|一首|首)?(?:歌曲|音乐|歌))?|"
                      r"(?:播(?:放)?|放|来)(?:一首|首)?(?:歌曲|音乐|歌)|音乐|歌曲)"
                      rf"[\s,，:：]*(?=(?:{_LISTEN}|(?:播(?:放)?|放|来)(?:一首|首)))")
_NOT_SONG = (r"^(?:新闻|热点|天气|课程|播客|小说|广播|访谈|录音|语音|故事|有声书|文件|视频|"
             r"(?:你|您|他|她)?(?:解释|分析|说说|说一下|讲讲|介绍一下|的看法))")


def song_reference(text):
    """Extract artist/title structure; quotes alone don't identify a media type."""
    value = re.sub(r"^(?:(?:好的?[，,]|嗯[，,]|让(?:它|他|管家)|请你?|麻烦你?|帮我|给我|那就|就)\s*)+", "", plain(text))
    masked = re.sub(_QUOTED, "〔标题〕", value)
    if (non_action(masked) or re.search(_FILM_CONTEXT + r"|提醒我|备忘|翻译|只(?:推荐|想知道)|不要|别放|先不|听(?:你|您)?(?:解释|介绍|分析|讲解|讲讲|说说|说一下)", masked)
            or re.match(r"^(?:看|观看|我想看|搜索|查找|找|记录|设置|打开|关闭|上传|发送|删除)", masked)):
        return None
    body = re.sub(r"^" + _SONG_VERB + r"\s*", "", value)
    body = re.sub(r"(?:这首|那首)?(?:歌曲|歌)(?:吧)?$", "", body)
    explicit = body != value
    match = re.fullmatch(r"(?P<artist>[^《》「」“”\"，,。；：:！？]{2,32}?)\s*(?:演唱的|唱的|的)\s*(?P<track>.+?)", body)
    if not match or (not explicit and not re.fullmatch(_QUOTED, match["track"])):
        return None
    artist = match["artist"].strip()
    track = match["track"].strip()
    if len(split_media_clauses(track)) != 1:
        return None  # An artist clause plus a separate request is not a title.
    quoted = re.fullmatch(_QUOTED, track)
    if quoted:
        track = quoted[1]
    if (not track or len(track) > 80 or any(c in track for c in "/\\<>\r\n|")
            or track in {"音乐", "歌曲", "歌", "歌单", "那首", "这首"}
            or re.search(r"^(?:一点|一些|我喜欢|随机)|[，,。；;！？]", artist)):
        return None
    return MediaIntent("title", track, artist)


def _track_title(part):
    quoted = re.fullmatch(_QUOTED, part)
    if quoted:
        return quoted[1]
    value = re.sub(_CLAUSE_PREFIX, "", part)
    marker = re.match(rf"^(?:{_LISTEN}|来|放|播(?:放)?)[\s:：]*"
                      r"(?:一首|首|一点|点|一些|些|歌曲|音乐|歌(?=[\s:：]))?[\s:：]*", value)
    if marker is None:
        return ""
    value = value[marker.end():].strip()
    quoted = re.fullmatch(_QUOTED + r"(?:这首歌|吧|呀|呢|啊)?", value)
    if quoted:
        return quoted[1]
    value = re.sub(r"(?:这首歌)?[吧呀呢啊]$|(?:这首歌|这首曲子|就好)$", "", value).strip()
    return value if (0 < len(value) <= 80 and not re.search(r"[/\\<>|\r\n，,;；]|^(?:音乐|歌曲|歌|一首|一首歌)$|"
                r"^(?:随便|随机|(?:你|请)?(?:帮我|给我)|一首|我想|我要)|都行|就行|选一首|挑一首|[^\s]的(?:歌|歌曲|作品)$", value)
                and not re.search(_NOT_SONG, value) and not new_task(value)) else ""


def music_request(text):
    """Resolve the requested action before considering any unquoted song title."""
    value = plain(text)
    # Speech recognition can add punctuation around a restart, or no pause at all.
    # Never remove text from a title explicitly quoted after a playback verb.
    if whole := re.fullmatch(_QUOTED, value):
        if re.match(rf"^(?:{_LISTEN}(?:一首|首)|播放(?:歌曲|音乐)|(?:来|放)(?:一首|首))", whole[1]):
            return music_request(whole[1])
    if non_action(re.sub(_QUOTED, "〔标题〕", value)):
        return MediaIntent("ignore") if re.search(_MUSIC_WORD, value) else None
    direct = re.sub(_CLAUSE_PREFIX, "", value)
    queue_object = r"(?:(?:当前|现有|这个|播放器(?:里面?|中)的|酷我(?:里面?|中)的|整个|全部))*?(?:播放列表|播放队列|列表歌单|列表|歌单)"
    if re.fullmatch(rf"(?:列表循环|循环(?:播放)?{queue_object})(?:吧)?", direct):
        return MediaIntent("queue_loop")
    if re.fullmatch(rf"(?:(?:继续|按顺序|顺序)?(?:播放|放)(?:一下)?{queue_object}|"
                    r"(?:按顺序|顺序)播放音乐)(?:吧)?", direct):
        return MediaIntent("queue")
    if re.search(r"音乐|歌曲|歌单|一首|一曲", direct):
        control = media_answer(direct)
        if control.action in {"stop", "pause", "play", "next", "previous"}:
            return control
    for _ in range(3):
        restart = _RESTART.match(value)
        if not restart:
            break
        value = value[restart.end():]
    masked = re.sub(_QUOTED, "〔标题〕", value)
    if re.search(r"^(?:我想|我要)?(?:看|播放|放)(?:一部)?(?:电影|影片|片子)|(?:电影|影片|片子)$", masked):
        return None
    split = [re.sub(_CLAUSE_PREFIX, "", part) for part in split_media_clauses(value, after_artist=True)]
    if len(split) > 1 and not non_action(masked) and not re.search(_MUSIC_VETO, masked):
        artist = ""
        typed_title = None
        for part in split:
            if not re.match(_MUSIC_START, part):
                continue
            distinct = song_reference(part)
            if distinct:
                typed_title = distinct
                artist = distinct.artist
                continue
            by_artist = media_answer(part)
            if by_artist.action == "artist":
                artist = by_artist.target
            elif by_artist.action in {"style", "shuffle"}:
                continue
            elif (title := _track_title(part)):
                typed_title = MediaIntent("title", title, artist)
        if typed_title:
            return typed_title
        # A pause can split a request immediately before the title. Preserve a
        # literal name but don't consume a new task or an off-topic sentence.
        if len(split) == 2 and re.fullmatch(_MUSIC_OPEN, split[0]) and re.search(_MUSIC_WORD, split[0]):
            tail = media_answer(split[1])
            if tail.action == "title" and not re.search(_NOT_SONG, tail.target) and not new_task(tail.target):
                title = tail.target if re.fullmatch(_QUOTED, split[1]) else _track_title("听" + split[1])
                if title:
                    return MediaIntent("title", title, tail.artist)
    exact = song_reference(value)
    if exact:
        return exact
    if not re.search(_MUSIC_WORD, masked):
        if (not non_action(masked) and not re.search(_MUSIC_VETO, masked)
                and re.match(rf"^(?:{_LISTEN}|来一首|放一首)", masked)
                and not re.search(r"天气|新闻|播客|小说|课程|解释|朗读|分析|你说|你的看法|录音|故事|语音", masked)
                and (named := _track_title(value))):
            return MediaIntent("title", named)
        return None
    if re.search(_MUSIC_VETO, masked) or non_action(masked):
        return MediaIntent("ignore")
    if re.search(r"提醒我|写(?:一段|一份)|翻译|(?:找|搜索).{0,12}(?:文件|目录)|设置|创建|定时", masked):
        return None
    # Quoted commas and words like “随便” are part of an explicit title.
    title = re.search(_QUOTED, value)
    if title and re.search(r"听|播放|放|来一首", masked):
        return MediaIntent("title", title[1])
    clauses = [re.sub(_CLAUSE_PREFIX, "", part.strip())
               for part in re.split(r"[,，。；;！？!?]|(?:(?<=音乐)|(?<=歌曲)|(?<=听歌))(?=你|帮我|给我|但)", value)
               if part.strip()]
    if any(re.search(r"(?:想|要|让我)(?:自己)?(?:选|挑)(?:一?首|歌)|打开(?:歌曲|音乐)选择|(?:我想|我要)点歌", part)
           for part in clauses):
        return MediaIntent("choose")
    if any(re.search(r"^(?:有(?:没有|什么)|推荐|介绍|给我推荐)", part) for part in clauses):
        return MediaIntent("suggest")
    if re.search(r"(?:听|放|播|来).{0,18}(?:我喜欢|我的口味|我平时听).{0,8}(?:音乐|歌曲|歌)", masked):
        return MediaIntent("shuffle")
    typed = [(part, media_answer(part)) for part in clauses if re.match(_MUSIC_START, part)]
    specific = [intent for _, intent in typed if intent.action in {"style", "artist"}]
    if specific:
        return specific[-1]
    for part, intent in reversed(typed):
        if not re.fullmatch(_MUSIC_OPEN, part) and intent.action == "title":
            if target := _track_title(part):
                return MediaIntent("title", target)
    if any(re.fullmatch(_MUSIC_OPEN, part) and re.search(_MUSIC_WORD, part) for part in clauses) or (
            re.search(_DELEGATE, masked) and (typed or re.search(r"听|播|放|选|挑", masked))):
        return MediaIntent("shuffle")
    if len(clauses) > 1 and typed:
        return MediaIntent("ignore")  # An unparsed sentence is not a song name.
    return None


def media_answer(text, music=True):
    value = plain(text)
    if music and (exact := song_reference(value)):
        return exact
    named = re.fullmatch(r"(?:(?:我想听|我要听|就听|播放歌曲|播放音乐|播放|就看|观看|看|听)\s*)?[《“\"]([^《》“”\"]{1,100})[》”\"]", value)
    if named:
        return MediaIntent("title", named[1])
    if not value or non_action(value) or is_cancel(value):
        return MediaIntent("ignore")
    if stop := re.fullmatch(r"(暂停|停止)(?:播放)?(?:音乐|歌曲|一下)?", value):
        return MediaIntent("stop" if stop[1] == "停止" else "pause")
    if re.fullmatch(r"(?:继续|恢复)(?:播放)?(?:音乐|歌曲|一下)?", value):
        return MediaIntent("play")
    if re.fullmatch(r"(?:播放|切到|切换到|换)?(?:下|上)一(?:首|曲)(?:歌)?", value):
        return MediaIntent("next" if "下一" in value else "previous")
    if re.search(_DELEGATE, value):
        return MediaIntent("shuffle")
    if music:
        stripped = re.sub(r"^(?:(?:我)?(?:想要?|要|就)?听|播放(?:歌曲|音乐)?|放(?:点|些|一首|首)?|来(?:点|些|一首|首)?|推荐)", "", value).strip()
        stripped = re.sub(r"^(?:点|些|一首|一些)", "", stripped)
        singer = re.fullmatch(r"([^，。！？]{2,20})的(?:歌(?:曲)?|音乐|作品)?", stripped)
        if singer:
            return MediaIntent("artist", singer[1])
        for style in STYLES:
            if re.fullmatch(re.escape(style) + r"(?:一点|点|类|风格|的)?(?:音乐|歌曲|歌)?(?:吧|就行)?", stripped):
                return MediaIntent("style", style)
        value = stripped
    if (new_task(value) or len(value) > 80 or re.search(r"[,，；;！？?!]|第[一二三四五六七八九十0-9]+(?:项|个|条)|"
            r"^(?:好(?:的)?|确认|行|可以|不|不是这|换成|换个|换一|播放|音乐|歌曲|电影|影片|片子|歌|一首|一部)$", value)):
        return MediaIntent("ignore")
    return MediaIntent("title", value) if value else MediaIntent("ignore")


def video_transition(text):
    """Only a safe, typed sequence: stop/pause video, optionally start music."""
    value = plain(text)
    if non_action(value):
        return None
    clauses = split_media_clauses(re.sub(r"(?:然后|接着|再)(?=(?:请|给我|帮我|放|播放|听|来))", "，", value))
    if not clauses:
        return None
    stop = re.fullmatch(r"(?:先)?(停止|暂停|停掉|停一下)(?:正在)?(?:播放)?(?:的)?(?:当前|现在|这个|这部)?"
                        r"(?:视频|电影|影片|影视|电视剧)(?:播放|一下)?", clauses[0])
    if stop is None:
        stop = re.fullmatch(r"(?:先)?(?:把|将|让)?(?:当前|现在|正在)?(?:播(?:放)?的)?(?:这部|这个)?"
                            r"(?:视频|电影|影片|电视剧)(?:先)?(停止|暂停|停掉|停一下|停一停)(?:播放)?", clauses[0])
    if stop is None:
        return None
    return ("pause" if stop[1] in {"暂停", "停一下", "停一停"} else "stop"), "，".join(clauses[1:])
