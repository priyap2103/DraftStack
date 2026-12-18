"""Who am I, and my organizations."""
from fastapi import APIRouter, Depends, HTTPException
import psycopg

from app.api.deps import acting_as, current_user, get_db, limit_default
from app.api.schemas import OrganizationCreate
from app.auth import AuthUser

router = APIRouter(prefix="/v1", tags=["me"])


def ensure_profile(conn: psycopg.Connection, user: AuthUser) -> None:
    """Create the user's profile on first sign-in (the policy only lets a person create THEIR OWN row)."""
    conn.execute("insert into profiles (id, email, display_name) values (%s, %s, %s) on conflict do nothing",
                 (user.id, user.email, user.email.split("@")[0][:100] or "user"))
    if conn.execute("select 1 from profiles where id = %s", (user.id,)).fetchone() is None:
        # the insert was skipped because this e-mail belongs to a different account
        raise HTTPException(409, "This e-mail address is already linked to another account.")


def _organizations(conn: psycopg.Connection, user: AuthUser) -> list[dict]:
    rows = conn.execute(
        "select o.id, o.name, o.slug, m.role from organization_memberships m join organizations o on o.id = m.organization_id"
        " where m.user_id = %s and m.status = 'active' and o.status = 'active' order by o.name", (user.id,)).fetchall()
    return [{"id": r[0], "name": r[1], "slug": r[2], "role": r[3]} for r in rows]


@router.get("/me")
def me(user: AuthUser = Depends(current_user), conn=Depends(get_db), _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        ensure_profile(conn, user)
        return {"user_id": user.id, "email": user.email, "organizations": _organizations(conn, user)}


@router.post("/organizations", status_code=201)
def create_organization(body: OrganizationCreate, user: AuthUser = Depends(current_user), conn=Depends(get_db),
                        _=Depends(limit_default)) -> dict:
    with acting_as(conn, user):
        ensure_profile(conn, user)
        org_id = conn.execute("select create_organization(%s, %s)", (body.name, body.slug)).fetchone()[0]
    return {"id": org_id, "name": body.name, "slug": body.slug, "role": "owner"}
