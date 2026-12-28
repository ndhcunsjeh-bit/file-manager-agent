from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class AppError(Exception):
    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)
    retryable: bool = False

    def __str__(self) -> str:
        return self.message


class WorkspaceError(AppError):
    pass


class SettingsError(AppError):
    pass


class AccountError(AppError):
    pass


class ToolRejectedError(AppError):
    pass


class PlanValidationError(AppError):
    def __init__(self, errors: list[str], message: str = "计划未通过校验"):
        super().__init__("PLAN_INVALID", message, {"errors": errors})
        self.errors = errors


class AgentStopped(AppError):
    pass


ERROR_USER_MESSAGES: dict[str, tuple[str, str]] = {
    "WORKSPACE_INVALID": ("工作区不可用", "请重新选择一个存在、可读写且不是系统目录的普通文件夹。"),
    "WORKSPACE_PROTECTED": ("不能选择系统目录", "磁盘根目录、Windows 与 Program Files 等系统位置不能作为工作区。"),
    "MODEL_NOT_CONFIGURED": ("还没有配置模型", "请在设置中填写兼容服务地址、模型名称和 API 密钥，再发送任务。"),
    "MODEL_AUTH": ("模型服务鉴权失败", "请检查 API 密钥是否有效；当前任务已保留，文件没有被修改。"),
    "MODEL_MODEL_UNAVAILABLE": ("模型不可用", "服务无法使用填写的模型名称，请到设置中确认模型后重试。"),
    "MODEL_INCOMPATIBLE": ("模型不支持工具调用", "请更换支持多轮结构化工具调用的兼容模型；当前文件没有被修改。"),
    "MODEL_RATE_LIMIT": ("模型服务繁忙", "请求被限流，稍后可手动重试；当前文件没有被修改。"),
    "MODEL_NETWORK": ("无法连接模型服务", "请检查网络和服务地址后重试；当前任务与文件都保持不变。"),
    "MODEL_TIMEOUT": ("模型响应超时", "当前任务已保留，可手动重试；规划阶段不会修改文件。"),
    "MODEL_SERVER": ("模型服务暂时异常", "服务返回错误，稍后可重试；当前文件没有被修改。"),
    "MODEL_REQUEST_REJECTED": ("模型拒绝了本次请求", "请检查服务地址与模型名称是否正确，或更换兼容模型后重试；文件没有被修改。"),
    "INVALID_MODEL_OUTPUT": ("模型输出不合法", "模型多次未返回合法工具调用，任务已安全停止，文件没有被修改。"),
    "PLAN_INVALID": ("计划未通过校验", "模型生成的计划不符合安全规则，任务已停止，文件没有被修改。"),
    "PLAN_TOO_LARGE": ("计划范围过大", "单次计划最多 50 项，请缩小范围或分批整理；文件没有被修改。"),
    "LIMIT_ROUNDS": ("达到模型决策轮数上限", "为避免循环，本次规划已停止，可以缩小要求后重试；文件没有被修改。"),
    "LIMIT_TOOL_CALLS": ("达到工具调用次数上限", "本次规划已停止，可以缩小范围后重试；文件没有被修改。"),
    "PLANNING_TIMEOUT": ("规划超时", "本次规划已达到 180 秒上限并安全停止；文件没有被修改。"),
    "LOOP_DETECTED": ("检测到重复调查", "模型连续重复相同工具调用，已停止本次规划；文件没有被修改。"),
    "TASK_CANCELLED": ("已停止本次整理", "没有执行任何写操作，工作区文件保持不变。"),
    "TASK_INTERRUPTED": ("上次规划被意外中断", "任务记录已保留，没有执行任何写操作；可以手动重试。"),
    "TASK_BUSY": ("当前任务仍在进行", "请等待当前调查结束，或先停止任务。"),
    "APPROVAL_STALE": ("审批已失效", "这份计划已被确认、执行、取消或被新版本取代，未创建新的执行批次；请查看最新记录。"),
    "PLAN_STALE": ("计划已过期", "文件或计划版本在确认前发生变化，请重新规划后再确认；没有文件被修改。"),
    "APPROVAL_INVALID": ("审批无效", "审批摘要或选中集合未通过校验，执行器已拒绝操作；没有文件被移动。"),
    "APPROVAL_SELECTION_INVALID": ("勾选集合无效", "选中的动作不属于当前计划，请重新勾选。"),
    "NO_OPERATION_SELECTED": ("尚未勾选动作", "请至少勾选一项要执行的动作。"),
    "NOTHING_TO_RETRY": ("没有可重试项", "当前没有失败或被停止的未完成动作；待人工核对项不会自动重试。"),
    "NOTHING_TO_UNDO": ("没有可撤销项", "本次整理没有仍处于已执行状态的文件；不会重复生成撤销记录。"),
    "UNDO_IN_PROGRESS": ("正在撤销", "请等待当前撤销完成，重复点击不会产生第二个撤销批次。"),
    "UNDO_STATE_CHANGED": ("撤销状态已变化", "文件可能已被恢复或正在处理，请刷新后查看。"),
    "EXECUTION_FAILED": ("执行失败", "没有任何文件成功移入目标位置；失败原因已写入账本，可查看报告后重试或重新规划。"),
    "EXECUTION_NEEDS_REVIEW": ("执行中断，需要人工核对", "文件位置或身份无法自动确认，已标记为待人工核对，不会覆盖或自动重跑。"),
    "EXECUTION_INTERRUPTED": ("执行被意外中断", "应用重启后确认没有文件被移动；未开始项已保留，可在核对后重试。"),
    "ACCOUNT_PHONE_INVALID": ("手机号格式不正确", "请输入 1 开头的 11 位大陆手机号。"),
    "ACCOUNT_PASSWORD_WEAK": ("密码不符合要求", "密码长度需为 6-32 位，且首尾不含空格。"),
    "ACCOUNT_NICKNAME_TOO_LONG": ("昵称过长", "昵称不超过 24 字；留空则显示脱敏手机号。"),
    "ACCOUNT_PHONE_EXISTS": ("该手机号已注册", "可直接用该手机号与密码登录，无需重复注册。"),
    "ACCOUNT_NOT_FOUND": ("账号不存在", "该手机号尚未注册，请先注册。"),
    "ACCOUNT_WRONG_PASSWORD": ("手机号或密码不正确", "为账号安全不提示具体是哪一项错误，请核对后重试。"),
    "ACCOUNT_CODE_REQUIRED": ("请输入验证码", "先点击“获取验证码”，再填入 6 位验证码。"),
    "ACCOUNT_CODE_INVALID": ("验证码不正确", "请核对 6 位验证码后重新输入；错误次数过多需重新获取。"),
    "ACCOUNT_CODE_EXPIRED": ("验证码已过期", "验证码 5 分钟内有效，请重新获取后再试。"),
    "ACCOUNT_CODE_COOLDOWN": ("验证码已发送", "为避免频繁发送，请等待倒计时结束后再获取。"),
    "ACCOUNT_SMS_FAILED": ("短信发送失败", "请检查网络与短信服务配置后重试；持续失败可在设置中切回本地演示模式。"),
    "ACCOUNT_SMS_NOT_CONFIGURED": ("短信服务配置不完整", "请到“设置 → 短信验证码”补全阿里云配置，或切回本地演示模式。"),
}


def user_error(error_code: str | None) -> tuple[str, str]:
    if not error_code:
        return ("发生了未预期的问题", "请重试；若问题持续，请查看本地诊断日志。")
    return ERROR_USER_MESSAGES.get(
        error_code,
        ("发生了未预期的问题", "当前任务已保留，请重试；若问题持续，请查看本地诊断日志。"),
    )

