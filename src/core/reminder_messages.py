"""Local reminder copy pools with scene-aware, non-repeating selection.

The pools stay local so routine reminders remain instant and usable offline.
Every public trigger produces exactly thirty alternatives (five openings times
six substantially different bodies).  Location is only used to select a scene;
it is never announced as an explicit ``在家``/``在公司`` prefix.
"""
from __future__ import annotations

import random
import threading
from collections import defaultdict, deque


MODE_OPENINGS = {
    "normal": ("", "提醒一下，", "时间到啦，", "小闹钟敲门，", "萌宠来报时："),
    "comfort": ("慢慢来，", "温柔提醒一下，", "先照顾好自己，", "不着急，", "轻轻提醒你："),
    "roast": ("友情催一下：", "小吐槽上线：", "敲黑板啦，", "别装没听见：", "萌宠巡逻发现："),
}


# These are not cosmetic mode labels.  They add trigger-specific emotional
# content before the scene action, so comfort and roast remain recognisably
# different throughout all thirty alternatives.
STYLE_LEADS = {
    "comfort": {
        "work_start": (
            "今天不用一下子做到完美，",
            "先稳稳地照顾好自己，",
            "给自己一个从容的开场，",
            "按你的节奏一步一步来，",
            "如果还有点困也没关系，",
            "我陪你慢慢切换状态，",
        ),
        "lunch": (
            "再忙也值得被好好照顾，",
            "辛苦一上午啦，",
            "先别逼自己一直撑着，",
            "身体的感受也很重要，",
            "工作可以暂停一小会儿，",
            "乖乖补充一点能量吧，",
        ),
        "nap_start": (
            "上午已经很努力啦，",
            "放心休息一小会儿，",
            "不用带着任务感入睡，",
            "先让紧绷的神经松下来，",
            "给自己一段安静时间，",
            "我帮你守着时间，",
        ),
        "nap_end": (
            "不用一下子完全清醒，",
            "慢慢醒来就好，",
            "午后的状态可以一点点找回，",
            "先温柔地叫醒身体，",
            "睡意还在也没关系，",
            "不急着立刻冲刺，",
        ),
        "off_work": (
            "今天已经做得够多啦，",
            "辛苦一整天了，",
            "未完成的事情不等于你的失败，",
            "可以安心把工作放下，",
            "把晚上的时间还给自己吧，",
            "我来替你按下今天的结束键，",
        ),
        "sleep": (
            "今天的你已经很辛苦了，",
            "烦心事可以先放在我这里，",
            "不必在今晚解决所有问题，",
            "让身体安心休息吧，",
            "明天醒来再慢慢处理，",
            "我轻轻替你收好今天，",
        ),
        "work": (
            "不用着急追赶进度，",
            "休息过后慢慢找回感觉，",
            "先完成一小步就很好，",
            "按舒服的节奏继续吧，",
            "不要求自己立刻满状态，",
            "我陪你开始下一小段，",
        ),
        "rest": (
            "你已经专注很久啦，",
            "先照顾一下疲惫的身体，",
            "暂停不是偷懒，",
            "辛苦啦，真的可以歇一会儿，",
            "先把紧绷感放下来，",
            "这几分钟只留给你自己，",
        ),
    },
    "roast": {
        "work_start": (
            "时间都替你着急了，",
            "再磨蹭，迟到理由库存要告急啦，",
            "瞌睡虫还没下班，你可得上班了，",
            "别和被窝上演难舍难分，",
            "今天的待办已经在门口堵你了，",
            "启动速度比老电脑还慢可不行，",
        ),
        "lunch": (
            "工作不会心疼你，胃可是会抗议的，",
            "你是准备靠空气完成下午的任务吗，",
            "键盘不能当午饭啃，",
            "再不吃饭，肚子要开全员大会了，",
            "忙得像老板，工资先不讨论，饭得先吃，",
            "午饭都快等成晚饭了，",
        ),
        "nap_start": (
            "眼皮都快自动关机了还硬撑，",
            "别演精力无限，电量已经见红啦，",
            "脑子卡成幻灯片就别继续加载了，",
            "工位不是耐力赛赛场，",
            "再不休息，下午只能靠咖啡抬着走，",
            "午休不用写申请书，",
        ),
        "nap_end": (
            "小懒虫的续费时间结束啦，",
            "再睡下去，下午要直接改名傍晚了，",
            "灵魂还没上线吗，系统开始催了，",
            "被窝的挽留先驳回，",
            "充电完成还赖着不拔插头呀，",
            "醒醒，待办已经在旁边热身了，",
        ),
        "off_work": (
            "下班铃都替你喊累了，",
            "别卷啦，工位不会给你发忠诚奖章，",
            "电脑都想关机，你还想续摊呢，",
            "老板没催你住下，别自己办年卡，",
            "加班姿势再标准，也不能当绩效翻倍，",
            "待办永远有下一条，今晚可不会重来，",
        ),
        "sleep": (
            "再熬下去，明天的你就要提起诉讼了，",
            "手机没睡够没关系，你睡不够是真难受，",
            "黑眼圈又不参与年终评优，",
            "别刷了，下一条视频也不会发奖金，",
            "你以为在熬夜，其实夜也在熬你，",
            "大脑都发下班通知了，",
        ),
        "work": (
            "休息额度到账又花完啦，",
            "文档不会趁你发呆自己长出来，",
            "灵感没等来，时间倒是跑得飞快，",
            "椅子已经认领你了，任务还没有，",
            "别把准备工作做成永久准备，",
            "摸鱼雷达刚刚响了一声，",
        ),
        "rest": (
            "你和椅子快焊成联名款了，",
            "再坐下去，腰要申请换主人了，",
            "眼睛盯屏幕这么久又没有加班费，",
            "工作狂勋章先摘一下，",
            "键盘都喘口气了，你还不歇呢，",
            "别演永动机，说明书上没这功能，",
        ),
    },
}


STYLE_BODY_OVERRIDES = {
    ("roast", "work_start", "home"): (
        "都快上班了还在磨蹭，迟到可不会听你解释。",
        "鞋还没穿？时间已经先出门了，赶紧带齐东西。",
        "再赖一会儿，工牌都要替你请假了。",
        "别和被窝深情告别啦，抓紧收拾，别踩点。",
        "路况都查完了，你还准备让包自己走吗？",
        "起床进度条卡住啦，背好东西赶紧出发。",
    ),
    ("roast", "off_work", "work"): (
        "呦！呦！呦！还加班呢？老板发工资也没见着这么积极！真是牛马不吃草，拼命拉稻草！",
        "下班铃响这么久还不走，工位准备给你发永久居住证吗？",
        "电脑都想关机了，你还在给空气表演奋斗精神呢？",
        "别卷啦，老板没催你住下，收好东西快撤。",
        "加班姿势再标准也不加倍发工资，保存文档回家啦。",
        "待办永远做不完，今晚却只有一份，关电脑走人。",
    ),
}


SCENE_BODIES = {
    "work_start": {
        "home": (
            "快上班了，抓紧收拾东西，别迟到。",
            "通勤倒计时开始，检查钥匙、手机和工牌，该出发啦。",
            "把水杯和随身物品带好，给路上留足时间。",
            "新的一天要开场啦，收拾利落就出门吧。",
            "看一眼路况，把该带的都带上，别踩点。",
            "该结束磨蹭模式啦，背上包准备出发。",
        ),
        "work": (
            "上班时间到了，放好东西，先理清今天的头等任务。",
            "工位已就绪，先花一分钟排好今天的优先级。",
            "电脑可以开工啦，先处理最重要的那件事。",
            "新一天开场，先把待办分成必须做和稍后做。",
            "坐稳啦，关掉无关页面，给第一项任务一个好开头。",
            "先喝口水整理桌面，然后进入今天的工作节奏。",
        ),
        "generic": (
            "上班时间快到了，确认行程和今天最重要的任务。",
            "新一天要开始啦，带齐东西，别让时间追着跑。",
            "该切换到工作节奏了，先确定第一件要完成的事。",
            "看一眼时间和路况，为今天留个从容的开场。",
            "上班倒计时开始，整理好随身物品和待办清单。",
            "准备开工啦，先从最清晰、最重要的一步开始。",
        ),
    },
    "lunch": {
        "home": (
            "到饭点啦，看看厨房或点份喜欢的午餐。",
            "先放下手里的事，认真吃顿午饭再继续。",
            "肚子该补充能量了，别拿零食糊弄午餐。",
            "午餐时间到，起身洗洗手，给自己好好做顿饭。",
            "先离开屏幕，把午饭吃热乎了再忙。",
            "该给自己充电啦，挑点清淡又有营养的午餐。",
        ),
        "work": (
            "到饭点啦，先保存进度，离开工位好好吃饭。",
            "午餐时间到，锁好屏幕，去给自己补充能量。",
            "先把工作放十几分钟，别让午饭一直等你。",
            "该去吃饭了，顺便走动一下，让眼睛也歇会儿。",
            "保存文档，拿上手机，午饭要趁热吃。",
            "别守着工位啃零食啦，正经午餐正在召唤你。",
        ),
        "generic": (
            "到饭点啦，先放下手里的事，好好吃午饭。",
            "午餐时间到，给身体补充能量再继续忙。",
            "肚子也有日程表，别让午饭一拖再拖。",
            "先保存进度，起身活动一下，然后去吃饭。",
            "午饭要按时吃，忙碌也不能把自己落下。",
            "该吃午饭啦，选点营养均衡、让胃舒服的。",
        ),
    },
    "nap_start": {
        "home": (
            "午睡时间到，拉好窗帘，舒服地眯一小会儿。",
            "先把手机放远一点，靠好枕头休息片刻。",
            "沙发和小毯子准备好了吗，短暂充个电吧。",
            "给闹钟留好时间，闭眼放松二十分钟。",
            "午间暂停一下，安静躺会儿，下午会更精神。",
            "把声音调小、光线调暗，该进入午休模式啦。",
        ),
        "work": (
            "午休时间到，锁好屏幕，找个舒服姿势眯一会儿。",
            "先离开工作页面，让眼睛和大脑都休息片刻。",
            "靠好椅背，设个闹钟，短暂补充一下精神。",
            "文档先保存，午间暂停二十分钟再继续。",
            "去休息区安静坐会儿，下午会更有状态。",
            "把消息提醒调低，闭眼放松一小会儿吧。",
        ),
        "generic": (
            "午睡时间到，短暂休息一下，下午会更精神。",
            "先把屏幕放下，闭眼放松二十分钟。",
            "给自己一个安静的午间暂停，别忘了设闹钟。",
            "午间充电开始，肩膀放松，慢慢呼吸。",
            "先暂停手里的事，小睡片刻再继续赶路。",
            "光线调暗一点，让眼睛和大脑都歇会儿。",
        ),
    },
    "nap_end": {
        "home": (
            "午睡结束啦，拉开窗帘，喝口水清醒一下。",
            "该离开被窝啦，洗把脸，慢慢恢复状态。",
            "伸个懒腰活动肩颈，给下午一个清爽开场。",
            "先坐起来醒醒神，再回到今天的安排。",
            "小憩完成，整理一下沙发和小毯子，准备继续。",
            "阳光请进来啦，喝两口水，赶走午后的困意。",
        ),
        "work": (
            "午休结束啦，洗把脸，喝口水再回到工位。",
            "伸个懒腰活动肩颈，先从简单任务找回状态。",
            "该醒醒神啦，整理桌面，准备下午的第一件事。",
            "午间充电完成，慢慢回到工作节奏。",
            "先走动两分钟再坐下，下午会舒服一点。",
            "屏幕可以重新点亮啦，先确认下午的优先级。",
        ),
        "generic": (
            "午睡结束啦，喝口水，慢慢恢复状态。",
            "伸个懒腰活动肩颈，给下午一个清醒的开场。",
            "小憩完成，先走动两分钟再继续。",
            "该醒醒神啦，洗把脸，从简单的事开始。",
            "午间充电完成，整理一下接下来的安排。",
            "先别急着冲刺，喝水、活动，再进入节奏。",
        ),
    },
    "off_work": {
        "home": (
            "下班点到了，合上远程工作页面，生活时间开始啦。",
            "今天的任务先到这里，电脑也该休息了。",
            "把剩下的事记到明天，别让工作占满整个晚上。",
            "收尾保存好，起身离开桌面，切换到生活频道。",
            "工作消息先静音一会儿，去吃饭、散步或放松吧。",
            "该收工啦，伸个懒腰，把晚上的时间还给自己。",
        ),
        "work": (
            "下班时间到了，快跑快跑，收好东西准备回家。",
            "先保存文档、关好电脑，今天可以收工啦。",
            "把未完成事项记到明天，别让工位留住你。",
            "下班铃已响，检查随身物品，轻松结束今天。",
            "今天的工作先到这里，收拾桌面就可以撤啦。",
            "电脑该休息了，确认收尾后就踏实回家吧。",
        ),
        "generic": (
            "下班时间到了，收好尾，把晚上的时间留给自己。",
            "今天先忙到这里，保存进度，安心收工吧。",
            "把没做完的事记到明天，现在该切换生活频道啦。",
            "一天的工作告一段落，检查物品，轻松结束今天。",
            "该收工啦，关掉工作页面，让大脑也下班。",
            "下班铃响了，完成最后的收尾就去好好放松。",
        ),
    },
    "sleep": {
        "home": (
            "该准备睡觉啦，洗漱完就让手机也休息。",
            "把灯光调暗一点，钻进被窝好好睡一觉。",
            "今天辛苦啦，拉好窗帘，给明天留足精神。",
            "睡眠时间到，放下屏幕，做几次慢呼吸。",
            "把烦心事留到明天，盖好被子安心休息。",
            "该结束熬夜模式了，洗漱、关灯、早点睡。",
        ),
        "work": (
            "已经很晚了，保存好进度，别再和工作一起熬夜。",
            "今天该收尾了，关好电脑，早点回去休息。",
            "睡眠时间到了，未完成的事明天再继续。",
            "别让屏幕陪你到深夜，收好东西准备休息吧。",
            "身体在催你下线啦，保存文档，结束今天。",
            "再忙也要睡觉，给明天的自己留一点精神。",
        ),
        "generic": (
            "该准备睡觉啦，放下屏幕，早点休息。",
            "睡眠时间到，把灯光调暗，慢慢放松下来。",
            "今天已经够辛苦了，剩下的事留给明天。",
            "让手机也休息一下，给自己一晚完整睡眠。",
            "该结束熬夜模式啦，洗漱后安心睡觉。",
            "深呼吸，松开肩膀，今晚好好睡一觉。",
        ),
    },
    "work": {
        "home": (
            "休息完成，整理桌面，开始下一段专注吧。",
            "喝完水就坐回来，先处理最清楚的那一步。",
            "该继续啦，关掉无关页面，把注意力收回来。",
            "伸展结束，坐稳后从优先级最高的任务开始。",
            "重新进入节奏，先给自己二十五分钟不被打扰的时间。",
            "桌面准备好了吗，下一轮专注现在开始。",
        ),
        "work": (
            "休息完成，回到工位，开始下一段专注吧。",
            "喝完水就回来，先处理优先级最高的任务。",
            "该继续啦，关掉无关页面，把注意力收回来。",
            "伸展结束，坐稳后从最清楚的一步开始。",
            "重新进入工作节奏，给自己一段不被打扰的时间。",
            "工位准备好了吗，下一轮专注现在开始。",
        ),
        "generic": (
            "休息结束，开始下一段专注吧。",
            "喝完水就回来，先处理最清楚的一步。",
            "该继续啦，把注意力收回到当前任务。",
            "伸展结束，从优先级最高的事开始。",
            "重新进入节奏，给自己一段不被打扰的时间。",
            "准备好了吗，下一轮专注现在开始。",
        ),
    },
    "rest": {
        "home": (
            "这一段忙完啦，离开桌面，去客厅走动一下。",
            "先暂停工作，接杯水，看看窗外放松眼睛。",
            "别继续黏着椅子啦，活动肩颈和手腕。",
            "保存进度，站起来走两圈，让身体缓一缓。",
            "屏幕先休息几分钟，你也去伸个懒腰。",
            "到休息时间啦，换个房间活动一下再回来。",
        ),
        "work": (
            "这一段完成啦，离开工位，去接杯水走动一下。",
            "先保存进度，看看远处，让眼睛休息几分钟。",
            "别和椅子粘在一起，活动肩颈和手腕。",
            "站起来去趟茶水间，让身体真正休息一会儿。",
            "屏幕先放下，绕一小圈再回来继续。",
            "到休息时间啦，离开桌面做几次舒展。",
        ),
        "generic": (
            "这一段完成啦，起来走动一下、喝口水。",
            "先保存进度，看看远处，让眼睛休息几分钟。",
            "别一直粘着椅子，活动肩颈和手腕。",
            "站起来走两圈，让身体真正缓一缓。",
            "屏幕先休息几分钟，你也伸个懒腰吧。",
            "到休息时间啦，离开桌面活动一下再继续。",
        ),
    },
}


GENERIC_BODIES = (
    "提醒时间到了，别忘了手头安排。",
    "你设置的提醒到时间啦。",
    "该处理这件事啦，先从第一步开始。",
    "时间已经到，记得完成这项安排。",
    "小提醒准时送达，现在可以行动啦。",
    "日程轻轻敲门，别把这件事忘掉。",
)


def _scene(presence: str) -> str:
    value = str(presence or "unknown").lower()
    return value if value in {"home", "work"} else "generic"


def _styled_bodies(kind: str, mode: str, scene: str, bodies) -> tuple[str, ...]:
    override = STYLE_BODY_OVERRIDES.get((mode, kind, scene))
    if override:
        return tuple(override)
    leads = STYLE_LEADS.get(mode, {}).get(kind)
    if not leads:
        return tuple(bodies)
    if len(leads) != len(bodies):
        raise AssertionError("style leads must match the six scene bodies")
    return tuple(lead + body for lead, body in zip(leads, bodies))


def reminder_variants(kind: str, mode: str = "normal",
                      presence: str = "unknown", label: str = "") -> tuple[str, ...]:
    """Return exactly thirty local messages for one reminder trigger."""
    normalized_kind = str(kind or "")
    normalized_mode = str(mode or "normal")
    scene = _scene(presence)
    entry = SCENE_BODIES.get(normalized_kind, {})
    bodies = entry.get(scene, entry.get("generic", GENERIC_BODIES))
    if kind not in SCENE_BODIES and label:
        bodies = tuple(line.replace("这件事", str(label)[:40]) for line in GENERIC_BODIES)
    bodies = _styled_bodies(normalized_kind, normalized_mode, scene, bodies)
    openings = MODE_OPENINGS.get(normalized_mode, MODE_OPENINGS["normal"])
    result = tuple(opening + body for opening in openings for body in bodies)
    if len(result) != 30:
        raise AssertionError("every reminder trigger must have exactly 30 variants")
    return result


TIMER_OPENINGS = ("", "叮咚，", "计时完成，", "萌宠来报时：", "小提醒：")
TIMER_FOCUS_BODIES = (
    "专注时间结束，起身活动一下吧。",
    "这一轮专注完成啦，喝口水、看看远处。",
    "专注任务到点，放松肩膀和眼睛再继续。",
    "做得不错，先离开屏幕走动两分钟。",
    "本轮专注顺利收官，该给大脑透透气啦。",
    "专注铃响了，保存进度，伸个懒腰吧。",
)
TIMER_COUNTDOWN_BODIES = (
    "倒计时结束啦。",
    "你设置的倒计时已经到点。",
    "时间到，本次倒计时完成。",
    "倒计时铃响啦，记得处理接下来的安排。",
    "这一轮计时结束，可以开始下一步啦。",
    "时间已经数到零，别错过接下来的事。",
)
TIMER_LABEL_BODIES = (
    "时间到了，该{label}了。",
    "你设置的“{label}”到时间啦。",
    "别忘了{label}，计时已经结束。",
    "提醒铃响啦，现在要{label}。",
    "约定的时间到了，准备{label}吧。",
    "该行动啦，接下来记得{label}。",
)

TIMER_STYLE_LEADS = {
    "comfort": {
        "focus": (
            "辛苦啦，", "慢慢收个尾，", "先松一口气，",
            "温柔地停一下，", "给自己一点奖励，", "别急着赶下一轮，"),
        "countdown": (
            "不着急，", "轻轻提醒你，", "慢慢来，",
            "记得照顾好自己，", "按自己的节奏，", "准备好了再行动，"),
        "label": (
            "不着急，", "轻轻提醒你，", "慢慢来，",
            "记得照顾好自己，", "按自己的节奏，", "准备好了再行动，"),
    },
    "roast": {
        "focus": (
            "不错嘛，居然坚持到了，", "闹钟都替你松口气，", "先别演工作狂了，",
            "CPU 都想下班了，", "这轮总算被你拿下，", "再卷椅子都要报警了，"),
        "countdown": (
            "别装没听见，", "时间都追到门口了，", "倒计时可没摸鱼，",
            "拖延症先靠边站，", "闹钟已经替你着急了，", "再磨蹭时间也不会倒流，"),
        "label": (
            "别装没听见，", "时间都追到门口了，", "倒计时可没摸鱼，",
            "拖延症先靠边站，", "闹钟已经替你着急了，", "再磨蹭时间也不会倒流，"),
    },
}


def timer_completion_variants(timer, mode: str = "normal") -> tuple[str, ...]:
    """Return thirty mode-specific focus/countdown completion alternatives."""
    if str(getattr(timer, "kind", "")) == "focus":
        bodies = TIMER_FOCUS_BODIES
        timer_kind = "focus"
    else:
        label = str(getattr(timer, "label", "") or "").strip()[:80]
        bodies = (tuple(template.format(label=label) for template in TIMER_LABEL_BODIES)
                  if label else TIMER_COUNTDOWN_BODIES)
        timer_kind = "label" if label else "countdown"
    normalized_mode = str(mode or "normal")
    if normalized_mode == "normal":
        openings = TIMER_OPENINGS
        styled_bodies = bodies
    else:
        openings = MODE_OPENINGS.get(normalized_mode, MODE_OPENINGS["normal"])
        leads = TIMER_STYLE_LEADS.get(normalized_mode, {}).get(timer_kind, ())
        styled_bodies = tuple(
            (leads[index] if index < len(leads) else "") + body
            for index, body in enumerate(bodies))
    result = tuple(opening + body for opening in openings for body in styled_bodies)
    if len(result) != 30:
        raise AssertionError("every timer completion must have exactly 30 variants")
    return result


SCHEDULE_OPENINGS = ("", "叮咚，", "日程来敲门啦：", "萌宠提醒你：", "别忘记哦，")
SCHEDULE_BODIES = (
    "日程到时间了，该{title}了。",
    "你记下的“{title}”现在要开始啦。",
    "约定的时间到了，记得{title}。",
    "备忘录准时提醒：{title}。",
    "现在该处理“{title}”这件事啦。",
    "时间到，接下来的安排是{title}。",
)

SCHEDULE_STYLE_LEADS = {
    "comfort": (
        "慢慢准备，", "别给自己太大压力，", "按你的节奏来，",
        "先深呼吸一下，", "温柔提醒你，", "准备好了就开始，"),
    "roast": (
        "别假装没看见，", "日程都比你积极，", "拖延症暂停营业，",
        "这回可别放鸽子，", "时间已经来催债了，", "再不动萌宠要替你上了，"),
}


def schedule_completion_variants(title: str, mode: str = "normal") -> tuple[str, ...]:
    """Return thirty mode-specific persistent schedule reminders."""
    clean = str(title or "日程事项").strip()[:120] or "日程事项"
    bodies = tuple(template.format(title=clean) for template in SCHEDULE_BODIES)
    normalized_mode = str(mode or "normal")
    if normalized_mode == "normal":
        openings = SCHEDULE_OPENINGS
        styled_bodies = bodies
    else:
        openings = MODE_OPENINGS.get(normalized_mode, MODE_OPENINGS["normal"])
        leads = SCHEDULE_STYLE_LEADS.get(normalized_mode, ())
        styled_bodies = tuple(
            (leads[index] if index < len(leads) else "") + body
            for index, body in enumerate(bodies))
    result = tuple(opening + body for opening in openings for body in styled_bodies)
    if len(result) != 30:
        raise AssertionError("every schedule completion must have exactly 30 variants")
    return result


_RANDOM = random.SystemRandom()
_MEMORY_LOCK = threading.Lock()
_MEMORY_HISTORY = defaultdict(lambda: deque(maxlen=12))


def choose_memory_variant(key: str, choices) -> str:
    """Choose randomly while avoiding recent wording and semantic body groups."""
    values = tuple(choices)
    if not values:
        return ""
    with _MEMORY_LOCK:
        history = _MEMORY_HISTORY[str(key)]
        exact_recent = set(list(history)[-10:])
        body_recent = {index % 6 for index in list(history)[-4:]} if len(values) == 30 else set()
        candidates = [
            index for index in range(len(values))
            if index not in exact_recent and index % 6 not in body_recent]
        if not candidates:
            candidates = [index for index in range(len(values)) if index not in exact_recent]
        if not candidates:
            candidates = list(range(len(values)))
        selected = _RANDOM.choice(candidates)
        history.append(selected)
    return values[selected]
