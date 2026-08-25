# -*- coding: utf-8 -*-
import re
import unicodedata
from typing import List, Dict
from utils.time_utils import parse_time_tag

class LrcParser:
    def __init__(self):
        self.headers: List[str] = []
        self.lines_text: List[str] = []
        self.translations: Dict[int, List[str]] = {}
        self.lines_timestamps: List[float] = [] # 存储每一行的原始时间戳 (秒)
        # 匹配制作人信息等非歌词行。
        # 判定条件收紧为「角色前缀（1-4 个角色字/英文前缀词）后紧跟冒号」，
        # 避免把以「和/唱/词」等字开头、40 字内含空格的普通歌词行误判为制作信息。
        _role_chars = "作詞词曲編编演唄唱混錄录母帶带制監监統筹统出繪绘調调畫画和聲声吉他貝贝鼓絃弦樂乐管奏"
        # 完整角色词：含「人/音/期/划」等歌词常用字、无法进入单字表的多字角色。
        # 按网易云/QQ音乐等主流来源的 credits 块实际形态归纳（长词在前保证交替优先匹配）。
        _full_roles = (
            "母带后期处理录音室|母带后期处理工程师|母带后期处理|母带工作室|母带工程师|母带"
            "|混音录音室|混音工程师|混音师|混音室|录制混缩|混音|混缩|缩混"
            "|录音助理|剪辑录音室|录音师|录音室|录音棚|人声录音|音频编辑|人声编辑|录制|錄音|录音"
            "|配唱制作人|监唱指导|和声配唱|和声编写|和声编配|和声|和聲|配唱|监唱"
            "|友情合唱|原唱|翻唱|伴唱|合唱|演唱"
            "|执行制作人|总制作人|制作人员|制作团队|制作发行|制作出品|制作人"
            "|营销推广|总营销|营销|宣发|宣传|推广"
            "|发行公司|发行运营|发行统筹|版权发行|版权商务|音乐统筹|发行|發行|统筹|統籌"
            "|企划|企劃|策划|策劃|出品人|出品"
            "|键盘合成|其他乐器|电吉他|木吉他|架子鼓|鼓手|乐器|钢琴|贝斯|貝斯|键盘|弦乐|弦樂"
            "|平面设计|视频制作|分镜|动画|封面|插画|插畫|题字|題字|排版|视频|字幕|压制|壓制|音频"
            "|特别鸣谢|特别感谢|翻译源自|翻译|翻譯|鸣谢|鳴謝|感谢|感謝|邮箱"
            "|后期|後期|调音|調音|调校|调教|词曲|改编"
        )
        # 允许无冒号空格分隔的极特异角色词（如「调音 Creuzer」「词曲 Evalia」）。
        # 仅收录不可能作为歌词开头词的角色，防止「吉他 声响起」类歌词被误杀。
        _loose_roles = (
            "调音|調音|词曲|后期|後期|调校|调教|混缩|缩混|母带"
            "|题字|題字|封面|插画|插畫|排版|混音"
        )
        # 英文角色词：支持 by / at / 逗号链 / & 链 / 冒号五种形态。
        # "Mixed, mastered by：" / "Directed & Organized by" / "Mixed at ..."
        _en_roles = (
            r"(?:Produced|Programmed|Programming|Arranged|Arrangement|Composed|Written|"
            r"Recorded|Mixed|Mastered|Directed|Organized|Vocal|Guitar|Bass|Drums?|"
            r"Strings?|Piano|Keyboard|Engineer|Studio)"
            r"(?:\s*,\s*[A-Za-z]+)*"
            r"(?:\s*&\s*[A-Za-z][A-Za-z ]*)?"
        )
        # 链分隔符：全角/半角斜杠、竖线、顿号、&、·、・
        _sep = r"\s*[／/・·&、｜|]\s*"
        # 链的每一段：完整角色词 / 单字角色组合 / 3D 等特殊段
        _chain_unit = r"(?:" + _full_roles + r"|[" + _role_chars + r"]{1,4}|3D)"
        self.credits_pattern = re.compile(
            # A. 单字角色组合链：仅认冒号（保持收紧，防止误杀「和/唱/词」开头的歌词行）
            r"^[" + _role_chars + r"]{1,4}(?:" + _sep + r"[" + _role_chars + r"]{1,4})*\s*[:：]"
            # B. 完整角色词链 + 可选中英混合后缀（覆盖「混音录音室Mixing Studio :」「和声Backing Vocal :」），
            #    后缀限长且不含标点，最终必须落到冒号
            r"|^" + _chain_unit + r"(?:" + _sep + _chain_unit + r")*"
            r"[\u4e00-\u9fa5A-Za-z0-9&/·\s]{0,28}?\s*[:：]"
            # C. 极特异角色词允许无冒号空格分隔（「调音 Creuzer」）
            r"|^(?:" + _loose_roles + r")\s+\S"
            # D. 英文角色词：by / at / 冒号结构天然特异，允许无冒号
            r"|^(?:" + _en_roles + r")\s*(?:[:：]|\bby\b|\bat\b)"
            # E. B站搬运标记，后接内容无需分隔符
            r"|^翻译源自"
            # F. 英文前缀缩写角色（沿用原逻辑；SP 为版权代理 Music Publishing 缩写）
            r"|^(?:Lyr|Com|Arr|Sin|Voc|Mix|Mas|Pro|Art|Cov|Gui|Bas|Dru|Str|SP)[A-Za-z]*\s*[:：]"
            # G. 方括号版权声明行：「【本作品已获得版权方授权，禁止翻唱商用…】」
            r"|^【[^】]*(?:版权|版權|授權|授权|翻录|翻唱|商用|转载|轉載|法律|转载请注明)[^】]*】",
            re.IGNORECASE
        )
        # 支持 [mm:ss], [mm:ss.xx], [mm:ss:xx]
        self.time_tag_pattern = re.compile(r'^\[\d{1,2}:\d{1,2}(?:[\.:]\d{1,3})?\]')
        # 分组1: 时间标签, 分组2: 内容
        self.tag_content_pattern = re.compile(r'^(\[\d{1,2}:\d{1,2}(?:[\.:]\d{1,3})?\])(.*)')
        # 用于移除行内所有时间标签
        self.remove_tags_pattern = re.compile(r'\[\d{1,2}:\d{1,2}(?:[\.:]\d{1,3})?\]')
        self.remove_html_pattern = re.compile(r'<.*?>')

    def _parse_srt(self, content: str) -> str:
        """解析 SRT 字幕：取每块的开始时间，文本按行合并为歌词行。"""
        self.headers = []
        self.lines_text = []
        self.translations = {}
        self.lines_timestamps = []

        content = content.lstrip('\ufeff').strip()
        blocks = re.split(r'\n\s*\n', content)
        time_line_pattern = re.compile(
            r'(\d{1,2}):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{1,2}):(\d{1,2})[,.](\d{1,3})'
        )

        for block in blocks:
            raw_lines = [line.strip() for line in block.splitlines() if line.strip()]
            if not raw_lines:
                continue

            start_seconds = None
            text_lines = []
            for line in raw_lines:
                match = time_line_pattern.search(line)
                if match:
                    h, m, s = int(match.group(1)), int(match.group(2)), int(match.group(3))
                    ms = int(match.group(4).ljust(3, '0'))
                    start_seconds = h * 3600 + m * 60 + s + ms / 1000.0
                elif not line.isdigit():
                    text_lines.append(line)

            if start_seconds is None:
                continue

            text = " ".join(text_lines).strip()
            if not text:
                continue

            self.lines_text.append(text)
            self.lines_timestamps.append(start_seconds)

        return "\n".join(self.lines_text)

    def parse(self, content: str, ext: str) -> str:
        self.headers = []
        self.lines_text = []
        self.translations = {}
        self.lines_timestamps = []

        if (ext or "").lower() == ".srt":
            return self._parse_srt(content)
        
        content = content.lstrip('\ufeff')
        lines = content.splitlines()
        
        last_time_tag = None
        current_index = -1
        
        for line in lines:
            line = line.strip()
            if not line: continue
            
            # 如果是头部标签 [ti:xxx] 等，通常不符合 time_tag_pattern (因为那是 key:value)
            # 但要注意 [00:12] 这种短标签。
            # 标准头部标签: [ti:Title], [ar:Artist]. 
            # 我们的 time_tag_pattern 要求数字开头。
            if line.startswith('[') and not self.time_tag_pattern.match(line):
                self.headers.append(line)
                continue
            
            match = self.tag_content_pattern.match(line)
            text_only = ""
            time_tag = ""
            
            if match:
                time_tag = match.group(1)
                text_content = match.group(2).strip()
                text_only = self.remove_tags_pattern.sub('', text_content)
                text_only = self.remove_html_pattern.sub('', text_only).strip()
            else:
                # 尝试移除行内所有标签
                text_only = self.remove_tags_pattern.sub('', line)
                text_only = self.remove_html_pattern.sub('', text_only).strip()
            
            if not text_only: continue
            
            # NFKC 规范化后再匹配：网页来源的歌词常把「音/人/调」等写成康熙部首变体
            # （如 U+2F09「⾳」），NFKC 可将其还原为常用字。仅用于判定，不修改存储的原文。
            if self.credits_pattern.match(unicodedata.normalize("NFKC", text_only)):
                self.headers.append(line)
                continue
            
            # 翻译行判定：如果时间标签相同，且已经有上一行
            if time_tag and time_tag == last_time_tag and current_index >= 0:
                if current_index not in self.translations:
                    self.translations[current_index] = []
                self.translations[current_index].append(text_only)
            else:
                self.lines_text.append(text_only)
                
                # 解析并存储时间戳
                ts_val = -1.0
                if time_tag:
                    try:
                        ts_val = parse_time_tag(time_tag) / 1000.0 # 转换为秒
                    except Exception:
                        ts_val = -1.0
                self.lines_timestamps.append(ts_val)
                
                current_index += 1
                last_time_tag = time_tag
        
        return "\n".join(self.lines_text)
