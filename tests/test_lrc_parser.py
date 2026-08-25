# -*- coding: utf-8 -*-
"""core.lrc_parser 单元测试。"""
from core.lrc_parser import LrcParser


LRC_SAMPLE = """[ti:Test Song]
[ar:Test Artist]
[00:01.00]第一行
[00:01.00]第一行翻译
[00:05.50]第二行
[00:09.00]作词：某人
"""


def test_parse_basic():
    parser = LrcParser()
    text = parser.parse(LRC_SAMPLE, ".lrc")

    assert text == "第一行\n第二行"
    assert parser.headers == ["[ti:Test Song]", "[ar:Test Artist]", "[00:09.00]作词：某人"]
    assert parser.lines_timestamps == [1.0, 5.5]
    assert parser.translations == {0: ["第一行翻译"]}


def test_parse_plain_text():
    parser = LrcParser()
    text = parser.parse("你好\n世界", ".txt")
    assert text == "你好\n世界"
    assert parser.lines_timestamps == [-1.0, -1.0]


def test_parse_strips_bom_and_html():
    parser = LrcParser()
    text = parser.parse("\ufeff[00:01.00]<span>你好</span>", ".lrc")
    assert text == "你好"
    assert parser.lines_timestamps == [1.0]
SRT_SAMPLE = """1
00:00:01,000 --> 00:00:03,000
第一句

2
00:00:04,500 --> 00:00:06,000
第二句
"""


def test_parse_srt():
    parser = LrcParser()
    text = parser.parse(SRT_SAMPLE, ".srt")

    assert text == "第一句\n第二句"
    assert parser.lines_timestamps == [1.0, 4.5]
    assert parser.headers == []
    assert parser.translations == {}


def test_parse_resets_timestamps_on_reparse():
    parser = LrcParser()
    parser.parse("[00:01.00]第一行", ".lrc")
    text = parser.parse("[00:02.00]第二行", ".lrc")

    assert text == "第二行"
    assert parser.lines_timestamps == [2.0]


def test_parse_srt_with_hour_timestamp():
    parser = LrcParser()
    text = parser.parse(
        "1\n01:00:01,000 --> 01:00:03,000\n超长音频\n",
        ".srt",
    )

    assert text == "超长音频"
    assert parser.lines_timestamps == [3601.0]

def test_parse_colon_fraction_timestamp():
    parser = LrcParser()
    text = parser.parse("[00:01:50]歌词", ".lrc")

    assert text == "歌词"
    assert parser.lines_timestamps == [1.5]


CREDITS_SAMPLE = """[00:00.00]制作人 : DECO*27
[00:00.20]Produced by : 玉井健二
[00:00.30]Recorded by 森真樹
[00:00.35]Mixed by 熊坂敏
[00:00.40]Programming & All Instruments：大濱健悟
[00:07.56]后期：沈逸丹
[00:07.86]调音 Creuzer
[99:00.00]翻译源自哔哩@someone
[00:10.00]真正的歌词
"""


def test_parse_filters_multichar_credits():
    parser = LrcParser()
    text = parser.parse(CREDITS_SAMPLE, ".lrc")

    assert text == "真正的歌词"
    assert parser.lines_timestamps == [10.0]
    assert len(parser.headers) == 8


FALSE_POSITIVE_SAMPLE = """[00:01.00]通称：愛情対象年齢
[00:02.00]唱 一首情歌给你听
[00:03.00]和 你在一起的每一天
[00:04.00]词 不达意的夜晚
[00:05.00]Produced no colon here
"""


def test_parse_keeps_lyrics_with_role_like_start():
    parser = LrcParser()
    text = parser.parse(FALSE_POSITIVE_SAMPLE, ".lrc")

    # 含冒号的真实歌词与角色字开头但无冒号的歌词均不得误杀
    assert text.splitlines() == [
        "通称：愛情対象年齢",
        "唱 一首情歌给你听",
        "和 你在一起的每一天",
        "词 不达意的夜晚",
        "Produced no colon here",
    ]


CREDITS_SLASH_CHAIN_SAMPLE = """[00:00.10]曲/词/编曲/混音/调校/吉他：-物理
[00:00.20]录音｜制作：力文
[00:00.30]策划/分镜/动画/3D/后期：MaxXing
[00:00.40]企划：王嘉晟
[00:00.50]出品人： Dylan刘勇
[00:00.60]邮箱：someone@163.com
[00:00.70]母带后期处理工程师 : Stephen Marcussen
[00:10.00]真正的歌词
"""


def test_parse_filters_slash_chain_and_multichar_roles():
    parser = LrcParser()
    text = parser.parse(CREDITS_SLASH_CHAIN_SAMPLE, ".lrc")

    assert text == "真正的歌词"
    assert parser.lines_timestamps == [10.0]
    assert len(parser.headers) == 7


CREDITS_MIXED_EN_SAMPLE = """[00:00.10]和声Backing Vocal : J.Sheon
[00:00.20]混音录音室Mixing Studio : Purring Sound Studio
[00:00.30]制作人Producer : 剃刀蒋RAZOR
[00:00.40]Mixed at prime sound studio form
[00:00.50]Mixed, mastered by：原口沙輔
[00:00.60]Recorded at Studio Device, prime sound studio form
[00:00.70]Directed & Organized by 曲谷鴻輝
[00:00.80]SP : 索尼音乐版权代理（北京）有限公司
[00:00.90]SP：字在声音乐
[00:20.00]真正的歌词
"""


def test_parse_filters_mixed_chinese_english_credits():
    parser = LrcParser()
    text = parser.parse(CREDITS_MIXED_EN_SAMPLE, ".lrc")

    assert text == "真正的歌词"
    assert parser.lines_timestamps == [20.0]
    assert len(parser.headers) == 9


COPYRIGHT_AND_RADICAL_SAMPLE = (
    "[00:00.10]【本音乐作品已获得版权方正版授权，任何人不得擅自翻唱或商用，违者将追究法律责任】\n"
    "[00:00.20]【未经著作权人许可 不得翻唱 翻录或使用】\n"
    # 「录⾳室」的 ⾳ 为康熙部首变体 U+2F09（非普通「音」U+97F3）
    "[00:00.30]录\u2f09室Recording Studio : 强力录音室Mega Force Studio\n"
    "[00:10.00]真正的歌词\n"
)


def test_parse_filters_copyright_notice_and_kangxi_radical():
    parser = LrcParser()
    text = parser.parse(COPYRIGHT_AND_RADICAL_SAMPLE, ".lrc")

    # 「⾳」为康熙部首变体 (U+2F09)，应经 NFKC 规范化后识别为「音」
    assert text == "真正的歌词"
    assert parser.lines_timestamps == [10.0]
    assert len(parser.headers) == 3
    # 存储的原文不得被 NFKC 改写
    assert any("\u2f09" in h for h in parser.headers)


ROLE_MID_LINE_SAMPLE = """[00:01.00]按下钢琴键奏出的音符不停徘徊
[00:02.00]吉他 声响起了吗
[00:03.00]贝斯 手指在滑动
[00:04.00]Keyboard solo starts here
[00:05.00]SP 不代表任何歌词含义
"""


def test_parse_keeps_lyrics_with_role_word_mid_line():
    parser = LrcParser()
    text = parser.parse(ROLE_MID_LINE_SAMPLE, ".lrc")

    # 角色词出现在行中而非行首、或行首但无冒号/by/at 结构，均不得误杀
    assert text.splitlines() == [
        "按下钢琴键奏出的音符不停徘徊",
        "吉他 声响起了吗",
        "贝斯 手指在滑动",
        "Keyboard solo starts here",
        "SP 不代表任何歌词含义",
    ]