"""Public live-stream hosts the media reader may open."""

LIVE_DOMAINS = (
    "douyincdn.com",
    # Some rooms return only pull-flv-f11.douyinliving.com /
    # pull-hls-f11.douyinliving.com addresses (a Tencent live CDN behind Douyin's own room
    # data); without this parent every candidate was dropped and the session had no sound.
    "douyinliving.com",
    "douyin.com",
    "bytevcloud.com",
    "pstatp.com",
    "snssdk.com",
    "kwai.net",
    "kwaicdn.com",
    "ksyuncdn.com",
    "kwimgs.com",
    "yximgs.com",
    "kuaishou.com",
    "gifshow.com",
    "ks-live-pull.com",
)
