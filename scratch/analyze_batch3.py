# -*- coding: utf-8 -*-
"""第三轮：检查新批次文件的无关信息残留与歌词保留情况。"""
import os
import re
import sys
import io

sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.lrc_parser import LrcParser

SRC = r"c:\Users\12698\.trae-cn\attachments\6a8858bfbe50f00b44e9e003"

# 本批 20 个文件（用户刚上传的）
NEW_BATCH = [
    "70c489ba-df56-4728-a223-b87f3969eda8_e09ea6b2-c016-4cdd-8275-e70d461e9cb9_[Alexandros] - 閃光.lrc",
    "6a272d4d-6eed-4c6f-ab08-e5e3b3729bbd_26762aed-e816-4cb4-bc37-7dd2cfd78515_25時、ナイトコードで。; KAITO - 熱異常 (feat. 宵崎奏&朝比奈まふゆ&東雲絵名&暁山瑞希&KAITO).lrc",
    "3cd97862-8cc5-45a9-9ac9-7aa1a53e05c9_0a925b20-f5a2-4d2c-8c24-3329739a6917_AIYUE,理名,塞壬唱片-MSR - Heavenly Me.lrc",
    "08383e83-3f36-4149-9740-31e4c26da1f3_a1180064-cf6d-4e3d-9439-3f90571f3775_Andrew Prahlow - Travelers' encore.lrc",
    "52c723a6-c92c-44be-b5ed-561a7abadb22_d27f6444-01b4-41f0-9493-7131c666eff7_Atena; GUMI; 鏡音リン - クローンクローン (feat. GUMI & 鏡音リン).lrc",
    "e8b3068a-8a46-4c89-a58e-b0b58305c855_36d4649d-2c42-4f5c-ac67-231f30a8896b_Ayase; Vivid BAD SQUAD; KAITO - シネマ (feat. 小豆沢こはね&白石杏&東雲彰人&青柳冬弥&KAITO).lrc",
    "e079070d-1d76-4433-ba90-dde4377023bf_b373b66a-0a54-4f2d-b88d-4a94bcdf1f6e_bk; 重音テト - 臙脂 ft. 重音テト.lrc",
    "a4d0e5cb-4f2e-4a0e-b62d-6c47555a58fb_7561fb3a-2402-43da-8db6-dfe6dff3a5ed_Bo Peep; 洛天依Official - 暗恋人类日记.lrc",
    "8b4bf32e-cb40-429f-85c6-4d59e5bf1a58_55bc1071-a0d1-4b80-82a6-79fdf733b4f0_ChiliChill - 下等马.lrc",
    "af63ca49-75c8-427f-8b69-e592d1de25f3_6ae16ada-2c27-4133-b813-ad1deb7958ac_ChiliChill; 洛天依Official - 我的悲伤是水做的.lrc",
    "f9cdf749-886a-45b8-b7cf-55332699bd9e_af716413-2e82-48c4-8519-4be3bb4093e0_Chinozo; 可不 - チーズ.lrc",
    "d9ffe47e-a3e7-4770-aa4d-49347cf8cff1_e2117344-97bd-4a11-b16d-f80940e8d8f3_ClariS - コネクト.lrc",
    "a900a26f-8e03-45c5-8730-93aaf834983a_002f1ece-40c5-4c7c-b93d-01e835c0da2c_DECO_27; 初音ミク - シンデレラ.lrc",
    "66938b5c-2726-4e37-be9e-347a75fb24f1_1b14ed74-f95c-4254-92e8-9f7bdbcfb317_DECO_27; 初音ミク - 勘違い性反希望症.lrc",
    "559ab712-1efe-423d-99f8-52c952a82627_8b34ff1f-ab84-4cbf-9a03-c034c76ccc34_DECO_27; 初音ミク - 弱虫モンブラン (Reloaded).lrc",
    "fe81f669-d7fa-492a-8bf0-7da40e0f3ca7_0e59c820-c74c-40cb-a64a-114a9089ec7f_DECO_27; 初音ミク - 妄想感傷代償連盟.lrc",
    "f3ada9fe-5fe7-4c03-9807-d25ddc3d74ac_32a0967c-cb8e-4ecb-a8fc-2dbd4edea02a_DECO_27; 初音ミク - 乙女解剖.lrc",
    "f4c9df8e-8750-429c-90d0-acba8f9aae96_3d470ece-97ef-41fc-8a05-d5b9c3db1326_DECO27,初音ミク - モニタリング.lrc",
    "dd09d1e2-9bb2-4983-b0a6-d66d78cbfc25_b598d77f-4f89-47e8-b365-90c37be9068b_Evalia - 所以我伸出了手 Feat.星尘.lrc",
    "a826b575-e566-47ba-9748-5ce20478c336_803312fa-6249-427b-ae0b-bf9820841fd9_Evalia; 星尘 - 我正下坠 Ft.星尘.lrc",
]

for f in NEW_BATCH:
    path = os.path.join(SRC, f)
    if not os.path.exists(path):
        print(f"缺失: {f[:60]}")
        continue
    with open(path, "r", encoding="utf-8-sig", errors="replace") as fh:
        raw = fh.read()
    p = LrcParser()
    p.parse(raw, ".lrc")
    name = f.split("_", 1)[1].replace(".lrc", "")[:38]
    n_raw = len([l for l in raw.splitlines() if l.strip()])
    n_trans = sum(len(v) for v in p.translations.values())
    print(f"{name:<40} raw={n_raw:<4} 歌词={len(p.lines_text):<4} 翻译={n_trans:<4} headers={len(p.headers):<3}")
    print(f"  首行: {p.lines_text[0][:36] if p.lines_text else None}")
    hdr_nontag = [h for h in p.headers if not re.match(r"^\[\w{2,3}:", h)]
    if hdr_nontag:
        print(f"  headers含时间戳行: {hdr_nontag[:4]}")
