from fastapi import APIRouter, Depends, Request

from app.core.auth import AuthUser, current_user

router = APIRouter(tags=["Notifications"])


@router.post("/notification-accounts/refresh")
def refresh_notification_accounts(request: Request, user: AuthUser = Depends(current_user)):
    """Drop the server's cached ``notification_accounts`` of the caller (the website calls this after
    adding, editing or deleting an account). Running recorders re-read them on their next alert;
    without this call the cache expires after NOTIFICATION_ACCOUNTS_CACHE_TTL_SECONDS anyway.
    Only ever touches the caller's own entry, so there is nothing to authorize beyond the JWT."""
    request.app.state.notification_accounts.invalidate(user.id)
    return {"refreshed": True}
