"""Errors raised by the identity layer; ``code`` is the legacy code of """

from __future__ import annotations

MESSAGES = {
    "phone_invalid": "请输入正确的 11 位手机号。",
    "captcha_required": "请先完成图形验证。",
    "captcha_invalid": "图形验证没通过，请换一张再试。",
    "code_invalid": "验证码不对，请检查后再输入。",
    "consent_required": "请先阅读并勾选同意用户协议和隐私政策。",
    "challenge_expired": "验证码已失效，请重新获取。",
    "claim_unavailable": "这台设备上的资料已经不能存到账号下了。",
    "claim_has_workspace": "你的账号下已经有资料，这台设备上的资料会保留，需要合并请联系我们。",
    "workspace_not_ready": "这台设备上正在重新开始，请稍后再试。",
    "login_required": "请先登录。",
    "login_disabled": "登录功能暂未开放。",
    "legal_doc_unavailable": "协议正文还在整理，上线前会在这里提供。",
    "account_disabled": "账号已停用，请联系我们。",
    "workspace_unavailable": "你的资料暂时不能使用，请联系我们。",
    "workspace_required": "需要先把这台设备上的资料存到你的账号，请点「去处理」。",
    "sms_rate_limited": "获取验证码太频繁，请稍后再试。",
    "sms_busy": "验证码发送繁忙，请稍后再试。",
    "claim_rate_limited": "操作太频繁，请稍后再试。",
    "verify_locked": "验证码输错次数太多，请稍后再试。",
    "sms_unavailable": "验证码暂时发不出去，请稍后再试。",
    "invalid_request": "请检查填写的内容。",
    # Python-interface errors for the admin line.
    "user_not_found": "找不到这个用户。",
    "workspace_not_found": "找不到这份资料。",
    "bind_not_allowed": "这份资料现在不能绑定。",
    "unbind_window_passed": "已经超过可以解除的期限。",
    "system_workspace_protected": "这份资料是共用的，不能执行这个操作，请先修改相关设置。",
    # account deletion.
    "deletion_blocked": "这个账号下有共用的资料，暂时不能注销，可以在「问题反馈」里告诉我们。",
    "deletion_exists": "这个账号已经申请注销了。",
    "deletion_not_cancellable": "已经过了可以撤销的期限，不能撤销注销了。",
    "account_deleting": "这个账号已注销，数据正在删除。",
    "deletion_not_found": "找不到这条注销记录。",
    "deletion_not_due": "冷静期还没结束，现在不能执行删除。",
    "deletion_state_invalid": "这条注销记录的状态已经变化，请刷新后再看。",
    "deletion_running": "删除正在进行，请稍后刷新查看进度。",
    "deletion_confirm_mismatch": "确认编号不对，请对照注销编号的前 8 位重新输入。",
    "deletion_unavailable": "当前服务不能执行删除，请稍后再试。",
    "workspace_deleting": "这份资料正在注销或已注销，不能执行这个操作。",
}

STATUS = {
    "phone_invalid": 422,
    "captcha_required": 428,
    "captcha_invalid": 422,
    "code_invalid": 422,
    "consent_required": 422,
    "challenge_expired": 410,
    "claim_unavailable": 409,
    "claim_has_workspace": 409,
    "workspace_not_ready": 409,
    "login_required": 401,
    "login_disabled": 403,
    "legal_doc_unavailable": 404,
    "account_disabled": 403,
    "workspace_unavailable": 403,
    "workspace_required": 409,
    "sms_rate_limited": 429,
    "sms_busy": 429,
    "claim_rate_limited": 429,
    "verify_locked": 429,
    "sms_unavailable": 503,
    "invalid_request": 422,
    "user_not_found": 404,
    "workspace_not_found": 404,
    "bind_not_allowed": 409,
    "unbind_window_passed": 409,
    "system_workspace_protected": 409,
    "deletion_blocked": 409,
    "deletion_exists": 409,
    "deletion_not_cancellable": 409,
    "account_deleting": 403,
    "deletion_not_found": 404,
    "deletion_not_due": 409,
    "deletion_state_invalid": 409,
    "deletion_running": 409,
    "deletion_confirm_mismatch": 422,
    "deletion_unavailable": 503,
    "workspace_deleting": 409,
}


class IdentityError(Exception):
    def __init__(self, code: str, status: int | None = None, details: dict | None = None):
        super().__init__(code)
        self.code = code
        self.status = status or STATUS.get(code, 400)
        self.message = MESSAGES.get(code, "无法完成这次操作。")
        self.details = details
