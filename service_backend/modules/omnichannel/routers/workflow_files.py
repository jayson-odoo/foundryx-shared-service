"""Upload a file for a workflow's Send message step, from the dashboard
(ecohub-nextjs #1477). The key route is in ``api_v1``."""
from fastapi import APIRouter, Depends, File, UploadFile, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.dependencies import require_permission
from app.models.user import User

from ..schemas import WorkflowFileResponse
from ..services import workflow_files

router = APIRouter()


@router.post("", response_model=WorkflowFileResponse, status_code=status.HTTP_201_CREATED)
def upload_workflow_file(
    file: UploadFile = File(...),
    current_user: User = Depends(require_permission("workflows.manage")),
    db: Session = Depends(get_db),
) -> WorkflowFileResponse:
    content = file.file.read(workflow_files.MAX_FILE_BYTES + 1)
    try:
        row = workflow_files.store_upload(
            db, current_user.tenant_id, None,
            content=content, filename=file.filename, created_by=current_user.id,
        )
    except workflow_files.WorkflowFileError as exc:
        raise workflow_files.upload_error(exc) from None
    return WorkflowFileResponse(**workflow_files.upload_response(row))
