"""实习僧薪资字体反爬破解。

现象:列表页里薪资/天数/时长/公司规模的数字都被替换成 PUA 区码点
(U+EF30 这类),配合自定义字体渲染,页面"看着正常",HTML 里全是乱码。

破解原理(博客核心素材):
1. 页面内联 @font-face 指向 /interns/iconfonts/file?rand=...,每次运行
   下载当页字体,保证映射与页面自洽(即使站点将来按请求轮换映射也成立);
2. 用 fontTools 读字体的 cmap:PUA 码点 -> 字形名;
3. 字形名没有被打乱,形如 uni31(即 Unicode 0x31 = '1')、uni4E09('三'),
   据此反推出真实字符。

实测映射在两次请求间一致,但解码不依赖这一点。
"""
import io
import logging
import re

from fontTools.ttLib import TTFont

log = logging.getLogger("intern-radar")

FONT_URL_RE = re.compile(r"url\((/interns/iconfonts/file\?[^)]*)\)")
# 字形名长度不定:uni31('1', 2位)、uni42('B', 2位)、uni4E09('三', 4位)
_GLYPH_NAME = re.compile(r"uni([0-9A-Fa-f]{1,5})")
# lxml 对不带分号的数字实体会残留字面文本,统一先转回字符
_LITERAL_ENTITY = re.compile(r"&#x([0-9A-Fa-f]{4,5});?")


def extract_font_url(html: str) -> str | None:
    """从页面内联样式中提取字体地址。"""
    m = FONT_URL_RE.search(html)
    return f"https://www.shixiseng.com{m.group(1)}" if m else None


def build_decoder(font_bytes: bytes):
    """构造一个 decode(text) -> str 的解码器,closure 里带上 cmap 映射。"""
    cmap = TTFont(io.BytesIO(font_bytes)).getBestCmap()

    def decode(text: str) -> str:
        text = _LITERAL_ENTITY.sub(
            lambda m: chr(int(m.group(1), 16)), text)
        out = []
        for ch in text:
            cp = ord(ch)
            if 0xE000 <= cp <= 0xF8FF and cp in cmap:  # PUA 区才需要查表
                m = _GLYPH_NAME.fullmatch(cmap[cp])
                if m:
                    out.append(chr(int(m.group(1), 16)))
                    continue
            out.append(ch)
        return "".join(out)

    return decode
