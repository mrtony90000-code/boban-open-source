"""Closed tag libraries.

Every label written into a persona must come from here; do not invent or rename labels.
The one exception is ``host_style``: the streamer's own style picks, whose
library lives in the knowledge base (see persona.style_tags) and is never model-proposed.
"""

import re

from . import style_tags

# ruff: noqa: E501  (library text is copied verbatim from the requirement)

_INTEREST_TEXT = (
    "颜值，美女，帅哥，变装，氛围感，纯欲，御姐，甜妹，港风，韩系，国风颜值，模特，颜值随拍，"
    "穿搭，小个子穿搭，大码穿搭，轻奢穿搭，老钱风，潮牌，素人改造，发型，美甲，美睫，彩妆，护肤，"
    "成分党，香水，美妆教程，美妆测评，三农，农村日常，赶海，果园种植，蔬菜种植，养殖，乡村美食，"
    "农产品带货，田园生活，户外打野，乡土纪实，农机，果树管护，农家手工，美食，家常菜，小吃，烧烤，"
    "火锅，探店，街头美食，烘焙，甜品，调酒，野食，预制菜测评，地方特色菜，美食教程，零食试吃，海鲜，"
    "快餐，钵钵鸡，卤味，汽车，新车测评，二手车，用车保养，学车，改装，摩托车，越野，房车，新能源车，"
    "汽车知识，车展，汽车探店，电摩，游戏，二次元，手游，端游，主机游戏，游戏解说，原神，王者，LOL，"
    "吃鸡，卡牌，棋牌，动漫，番剧，手办，cos，JK，洛丽塔，古风，ACG，同人，国漫，旅行户外，旅游攻略，"
    "风景，民宿，酒店探店，露营，徒步，钓鱼，登山，骑行，自驾，海边，古镇，城市打卡，户外装备，宠物，"
    "猫咪，狗狗，边牧，柯基，爬宠，异宠，宠物训练，宠物喂养，宠物医疗，宠物好物，萌宠日常，母婴亲子，"
    "育儿，新生儿，宝宝辅食，早教，孕妇，产后修复，童装，母婴用品，亲子日常，学龄前，小学生，宝妈，"
    "奶爸，家居家装，装修，全屋定制，软装，家具，老钱风家装，家电，智能家居，收纳，租房改造，卫浴，"
    "厨房好物，庭院设计，数码科技，手机，电脑，平板，相机，索尼 FX3，耳机，苹果设备，数码测评，"
    "AI 工具，编程，监控，路由器，无人机，电子产品开箱，情感，恋爱，婚姻，婆媳，原生家庭，情绪，治愈，"
    "心理，脱单，婚姻修复，深夜情感，人间清醒，短剧剧情，重生，逆袭，虐渣，总裁，豪门，穿越，复仇，"
    "甜宠，家庭短剧，反转短剧，红果短剧，短剧解说，科普教育，冷知识，天文地理，生物科普，法律，财税，"
    "职场，公考，教资，历史，国学，书法，文化课，技能教学，办公软件，摄影教学，体育健身，篮球，足球，"
    "羽毛球，跑步，健身，力量训练，瑜伽，普拉提，搏击，游泳，台球，健美，音乐舞蹈，流行歌，翻唱，乐器，"
    "DJ，古典乐，街舞，民族舞，古典舞，唱歌，对口型，现场弹唱，财经职场，创业，副业，做生意，开店，电商，"
    "美团外卖，财税，股票基金，贷款，职场沟通，求职，销售，个体户，文化艺术，国画，油画，手工，木雕，"
    "文玩，手串，瓷器，书法，非遗，传统文化，博物馆，人文历史，影视娱乐，电影解说，电视剧，综艺，明星，"
    "娱乐圈，搞笑段子，整活，脱口秀，喜剧，怀旧影视，生活随拍，日常 vlog，市井生活，魔术，潮玩，开箱，"
    "好物分享，省钱，旧货，集市，健康，养生，减脂，慢病管理，口腔，骨科，睡眠，心理健康，焦虑抑郁，食疗，"
    "体检，康复"
)
_CROWD_TEXT = (
    "00 后，95 后，90 后，80 后，70 后，60 后，20-25 岁，26-30 岁，31-40 岁，41-50 岁，50+，男性粉，"
    "女性粉，颜控粉，身材粉，短剧粉，钓鱼党，学生党，打工族，老板，车主，文玩爱好者，平价党，性价比党，"
    "轻奢党，高端消费，薅羊毛党"
)
_STYLE_TEXT = "温柔妩媚型，斯文沉稳型，搞笑整活型，干货严肃型，接地气乡土型，高冷御姐型，活泼元气型，成熟大叔型"


def _split(text):
    return tuple(dict.fromkeys(t.strip() for t in text.split("，") if t.strip()))


INTEREST = _split(_INTEREST_TEXT)
CROWD = _split(_CROWD_TEXT)
STYLES = _split(_STYLE_TEXT)

# Category heads in the order the library lists them; each head owns the labels after it.
INTEREST_HEADS = (
    "颜值",
    "三农",
    "美食",
    "汽车",
    "游戏",
    "旅行户外",
    "宠物",
    "母婴亲子",
    "家居家装",
    "数码科技",
    "情感",
    "短剧剧情",
    "科普教育",
    "体育健身",
    "音乐舞蹈",
    "财经职场",
    "文化艺术",
    "影视娱乐",
    "生活随拍",
    "健康",
)


def _groups():
    groups, head = {}, None
    for tag in INTEREST:
        if tag in INTEREST_HEADS:
            head = tag
        groups.setdefault(head, []).append(tag)
    return {k: tuple(v) for k, v in groups.items()}


INTEREST_GROUPS = _groups()
GROUP_OF = {tag: head for head, tags in INTEREST_GROUPS.items() for tag in tags}

# Option lists named in 功能1/2/4/5 of the requirement. Program rejects anything else.
ENUMS = {
    "personality": ("温柔", "活泼", "耿直", "毒舌", "社牛", "慢热", "憨厚", "高冷"),
    "emotion": ("外放", "平缓", "撒娇"),
    "distance": ("亲近", "礼貌", "高冷"),
    "pace": ("快", "中等", "慢"),
    "sentence_length": ("短句为主", "长句居多"),
    "voice_texture": ("软萌", "元气", "温柔", "爽快"),
    "sentence_type": ("反问句", "陈述句", "撒娇句", "感叹句"),
    "copy_style": ("文艺", "口语化", "极简", "带表情"),
    "dialect": ("说方言", "普通话为主"),
    "fan_needs": ("颜值", "才艺", "唠嗑", "学东西"),
    "reply_style": ("感谢型", "互怼型", "唠嗑型"),
    "reply_length": ("短", "中等", "长"),
    "proactive": ("经常主动抛话题", "偶尔抛话题", "很少主动抛话题"),
    "joke_scale": ("放得开", "适度", "克制"),
    "negative_handling": ("无视", "解释", "回怼"),
}
ENUM_TITLES = {
    "personality": "整体性格",
    "emotion": "情绪表达",
    "distance": "距离感",
    "pace": "语速",
    "sentence_length": "句子长短",
    "voice_texture": "语气质感",
    "sentence_type": "喜欢的句式",
    "copy_style": "文案风格",
    "dialect": "方言",
    "fan_needs": "粉丝来看什么",
    "reply_style": "回复风格",
    "reply_length": "回复长短",
    "proactive": "主动找话题",
    "joke_scale": "开玩笑的尺度",
    "negative_handling": "负面评论处理",
}
# How many labels each field keeps (通用规则 3: interest tags are not capped at 1-2).
FIELD_LIMITS = {
    "core_style": 2,
    "supplementary": 6,
    "content_interest": 20,
    "fan_interest": 20,
    "crowd": 12,
    "personality": 2,
    "fan_needs": 2,
    "sentence_type": 2,
    style_tags.FIELD: style_tags.LIMIT,
}
TAG_FIELDS = {
    "core_style": STYLES,
    "supplementary": INTEREST,
    "content_interest": INTEREST,
    "fan_interest": INTEREST,
    "crowd": CROWD,
    **ENUMS,
    style_tags.FIELD: style_tags.TAGS,
}
# Content side and fan-circle side are stored apart (通用规则 4).
CONTENT_FIELDS = ("core_style", "supplementary", "content_interest", style_tags.FIELD)
FAN_FIELDS = ("fan_interest", "crowd")

# Platform category names (抖音指数 / 巨量榜单 / 星图 / 作品 video_tag) → library labels.
# Unmapped names are dropped rather than coined.
PLATFORM_MAP = {
    "随拍": ("生活随拍",),
    "生活": ("生活随拍",),
    "日常": ("日常 vlog",),
    "vlog": ("日常 vlog",),
    "颜值": ("颜值",),
    # "剧情" (platform) is any scripted video, not 短剧: unmapped so it cannot lift drama memes.
    "短剧": ("短剧剧情",),
    "美食": ("美食",),
    "音乐": ("音乐舞蹈",),
    "舞蹈": ("音乐舞蹈",),
    "唱歌": ("唱歌",),
    "翻唱": ("翻唱",),
    "乐器": ("乐器",),
    "才艺": ("音乐舞蹈",),
    "亲子": ("母婴亲子",),
    "母婴": ("母婴亲子",),
    "时尚": ("穿搭",),
    "穿搭": ("穿搭",),
    "美妆": ("彩妆",),
    "三农": ("三农",),
    "农村": ("农村日常",),
    "生活家居": ("家居家装",),
    "家居": ("家居家装",),
    "房产": ("家居家装",),
    "体育": ("体育健身",),
    "运动": ("体育健身",),
    "健身": ("健身",),
    "游戏": ("游戏",),
    "二次元": ("二次元",),
    "动漫": ("动漫",),
    "汽车": ("汽车",),
    "旅行": ("旅行户外",),
    "旅游": ("旅行户外",),
    "户外": ("旅行户外",),
    "钓鱼": ("钓鱼",),
    "宠物": ("宠物",),
    "萌宠": ("萌宠日常",),
    "搞笑": ("搞笑段子",),
    "幽默": ("搞笑段子",),
    "情感": ("情感",),
    "科技": ("数码科技",),
    "数码": ("数码科技",),
    "知识": ("科普教育",),
    "教育": ("科普教育",),
    "科普": ("科普教育",),
    "校园": ("文化课",),
    "财经": ("财经职场",),
    "职场": ("职场",),
    "健康": ("健康",),
    "医疗": ("健康",),
    "影视": ("影视娱乐",),
    "娱乐": ("影视娱乐",),
    "明星": ("明星",),
    "综艺": ("综艺",),
    "文化": ("文化艺术",),
    "艺术": ("文化艺术",),
    "人文": ("人文历史",),
    "历史": ("历史",),
    "国学": ("国学",),
    "法律": ("法律",),
    "摄影": ("摄影教学",),
    "手工": ("手工",),
    "非遗": ("非遗",),
    "魔术": ("魔术",),
    "潮玩": ("潮玩",),
}

# Platform age bands → crowd labels (2026 generations). Ambiguous spans map only to the band.
AGE_MAP = {
    # One library label per platform band (closest range), so "26-30 岁" and "95 后" never
    # appear together for the same fans.
    "18-23": ("20-25 岁",),
    "24-30": ("26-30 岁",),
    "31-40": ("31-40 岁",),
    "41-50": ("41-50 岁",),
    "50-": ("50+",),
    "50+": ("50+",),
    ">50": ("50+",),
    "50以上": ("50+",),
}
GENDER_MAP = {"男": "男性粉", "男性": "男性粉", "女": "女性粉", "女性": "女性粉"}

# Short-drama vocabulary (通用规则 5). Viewer text hitting it lifts the drama-meme cap.
DRAMA_WORDS = re.compile(r"短剧|红果|重生|虐渣|逆袭|总裁|豪门|穿越|复仇|甜宠|战神|赘婿")
# The one style that suppresses hot memes and drama memes downstream (通用规则 6).
CALM_STYLE = "斯文沉稳型"


def valid(field, tag):
    return tag in TAG_FIELDS.get(field, ())


def platform_tags(name):
    """Map one platform category name to library labels; exact library hits pass through."""
    name = str(name or "").strip()
    if not name or name.startswith("未分类"):
        return ()
    if name in INTEREST:
        return (name,)
    if name in PLATFORM_MAP:
        return PLATFORM_MAP[name]
    for key, tags in PLATFORM_MAP.items():
        if key in name:
            return tags
    return ()


def age_tags(band):
    band = str(band or "").replace(" ", "").replace("岁", "")
    return AGE_MAP.get(band, ())


def library_view():
    """Field → {title, options, limit} for the persona page's label editor."""
    titles = {
        "core_style": "核心人设",
        "supplementary": "补充人设",
        "content_interest": "主营内容标签",
        "fan_interest": "粉丝圈层兴趣",
        "crowd": "粉丝人群属性",
        **ENUM_TITLES,
        style_tags.FIELD: style_tags.TITLE,
    }
    view = {
        field: {
            "title": titles[field],
            "options": list(options),
            "limit": FIELD_LIMITS.get(field, 1),
        }
        for field, options in TAG_FIELDS.items()
    }
    view[style_tags.FIELD]["groups"] = style_tags.library_view()["groups"]
    return view
