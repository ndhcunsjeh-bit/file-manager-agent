from __future__ import annotations

from dataclasses import dataclass

from file_manager.agent.duplicate_service import DuplicateService
from file_manager.capabilities.service import CapabilityService
from file_manager.agent.orchestrator import AgentOrchestrator
from file_manager.agent.plan_validator import PlanValidator
from file_manager.agent.tool_gateway import ToolGateway
from file_manager.config import (
    CREDENTIAL_SMS_SERVICE,
    CREDENTIAL_SMS_USERNAME,
    AppPaths,
    ensure_app_paths,
)
from file_manager.indexing.parsers import TextExtractor
from file_manager.services.account_service import AccountService
from file_manager.services.approval_service import ApprovalService
from file_manager.services.execution_service import ExecutionService
from file_manager.services.file_service import FileLibraryService
from file_manager.services.maintenance_service import MaintenanceService
from file_manager.services.screenshot_service import ScreenshotService
from file_manager.services.settings_service import CredentialStore, KeyringCredentialStore, SettingsService
from file_manager.services.sms_service import SmsService
from file_manager.services.workspace_service import WorkspaceService
from file_manager.storage.database import Database
from file_manager.storage.repositories import (
    ApprovalRepository,
    FileOperationRepository,
    FileRepository,
    ScreenshotRepository,
    SettingsRepository,
    TaskRepository,
    UserRepository,
    WorkspaceRepository,
)


@dataclass
class AppContext:
    paths: AppPaths
    db: Database
    workspace_repo: WorkspaceRepository
    file_repo: FileRepository
    task_repo: TaskRepository
    approval_repo: ApprovalRepository
    operation_repo: FileOperationRepository
    settings_repo: SettingsRepository
    user_repo: UserRepository
    sms_service: SmsService
    account_service: AccountService
    screenshot_repo: ScreenshotRepository
    screenshot_service: ScreenshotService
    workspace_service: WorkspaceService
    file_service: FileLibraryService
    settings_service: SettingsService
    duplicate_service: DuplicateService
    tool_gateway: ToolGateway
    plan_validator: PlanValidator
    orchestrator: AgentOrchestrator
    approval_service: ApprovalService
    execution_service: ExecutionService
    maintenance_service: MaintenanceService
    capabilities: CapabilityService


def build_context(
    *,
    paths: AppPaths | None = None,
    credentials: CredentialStore | None = None,
    sms_credentials: CredentialStore | None = None,
    orchestrator_overrides: dict | None = None,
) -> AppContext:
    resolved_paths = ensure_app_paths(paths)
    db = Database(resolved_paths.db_path)
    db.migrate()
    workspace_repo = WorkspaceRepository(db)
    file_repo = FileRepository(db)
    task_repo = TaskRepository(db)
    approval_repo = ApprovalRepository(db)
    operation_repo = FileOperationRepository(db)
    settings_repo = SettingsRepository(db)
    user_repo = UserRepository(db)
    sms_service = SmsService(
        settings_repo,
        sms_credentials
        or KeyringCredentialStore(service=CREDENTIAL_SMS_SERVICE, username=CREDENTIAL_SMS_USERNAME),
    )
    account_service = AccountService(user_repo, settings_repo, sms=sms_service)
    workspace_service = WorkspaceService(workspace_repo, file_repo)
    file_service = FileLibraryService(file_repo, TextExtractor())
    settings_service = SettingsService(settings_repo, credentials)
    screenshot_repo = ScreenshotRepository(db)
    duplicate_service = DuplicateService(file_repo)
    approval_service = ApprovalService(task_repo, approval_repo)
    execution_service = ExecutionService(
        tasks=task_repo,
        approvals=approval_repo,
        operations=operation_repo,
        files=file_repo,
        workspaces=workspace_repo,
    )
    maintenance_service = MaintenanceService(db, file_repo, task_repo)
    capabilities = CapabilityService(
        db,
        data_dir=resolved_paths.data_dir,
        settings_service=settings_service,
        settings_repo=settings_repo,
        workspace_repo=workspace_repo,
    )

    def _screenshot_vision_adapter():
        from file_manager.agent.model_adapter import OpenAICompatibleAdapter

        return OpenAICompatibleAdapter(settings_service.resolve_ready_config())

    screenshot_service = ScreenshotService(
        screenshot_repo,
        settings_repo,
        store_root=resolved_paths.data_dir / "screenshots",
        embeddings=capabilities.embeddings,
        audit=capabilities.audit,
        adapter_factory=_screenshot_vision_adapter,
        privacy_guard=capabilities.guard,
    )
    tool_gateway = ToolGateway(
        files=file_repo,
        workspaces=workspace_repo,
        file_service=file_service,
        duplicates=duplicate_service,
        capabilities=capabilities,
    )
    plan_validator = PlanValidator(file_repo, duplicate_service, suggestions=capabilities.suggestion_repo)
    orchestrator_kwargs = {
        "workspaces": workspace_repo,
        "files": file_repo,
        "tasks": task_repo,
        "settings": settings_service,
        "tool_gateway": tool_gateway,
        "plan_validator": plan_validator,
        "approvals": approval_repo,
    }
    if orchestrator_overrides:
        orchestrator_kwargs.update(orchestrator_overrides)
    orchestrator = AgentOrchestrator(**orchestrator_kwargs)
    return AppContext(
        paths=resolved_paths,
        db=db,
        workspace_repo=workspace_repo,
        file_repo=file_repo,
        task_repo=task_repo,
        approval_repo=approval_repo,
        operation_repo=operation_repo,
        settings_repo=settings_repo,
        user_repo=user_repo,
        sms_service=sms_service,
        account_service=account_service,
        screenshot_repo=screenshot_repo,
        screenshot_service=screenshot_service,
        workspace_service=workspace_service,
        file_service=file_service,
        settings_service=settings_service,
        duplicate_service=duplicate_service,
        tool_gateway=tool_gateway,
        plan_validator=plan_validator,
        orchestrator=orchestrator,
        approval_service=approval_service,
        execution_service=execution_service,
        maintenance_service=maintenance_service,
        capabilities=capabilities,
    )

