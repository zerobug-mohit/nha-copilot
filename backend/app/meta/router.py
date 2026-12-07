"""Reference lists for the input box (place suggestions). Public LGD names,
not dataset rows; role-aware: viewers (state level only) get states only."""
from fastapi import APIRouter, Depends

from app.auth.jwt import CurrentUser, get_current_user
from app.sql_safety.rbac_filter import ROLE_LEVELS

router = APIRouter(prefix="/meta", tags=["meta"])


@router.get("/places")
def places(user: CurrentUser = Depends(get_current_user)):
    from app.semantic.geography import get_geography

    p = get_geography().places()
    if ROLE_LEVELS.get(user.role, 0) < ROLE_LEVELS["analyst"]:
        return {"states": p["states"], "districts": []}
    return p
