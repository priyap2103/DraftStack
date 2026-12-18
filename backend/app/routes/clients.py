"""Clients of the agency (the people proposals are written for)."""
from uuid import UUID

from fastapi import APIRouter, Depends

from app.api.deps import acting_as, check_access, current_user, get_db, limit_default
from app.api.schemas import ClientCreate
from app.auth import AuthUser
from app.database import proposals_repo as repo

router = APIRouter(prefix="/v1/organizations/{org_id}/clients", tags=["clients"])


@router.get("")
def list_clients(org_id: UUID, user: AuthUser = Depends(current_user), conn=Depends(get_db), _=Depends(limit_default)) -> list[dict]:
    with acting_as(conn, user):
        check_access(conn, org_id)
        return repo.list_clients(conn, org_id)


@router.post("", status_code=201)
def create_client(org_id: UUID, body: ClientCreate, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                  _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        check_access(conn, org_id)
        return repo.create_client(conn, org_id, user.id, body.name, body.industry, body.website, body.notes)
