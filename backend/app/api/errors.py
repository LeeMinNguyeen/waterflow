"""The database starts every error a user can cause with a code ("owner_required: ..."): the API returns the
code as `detail` for the apps to translate, and the English text after it stays in the logs."""
import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from psycopg import errors as pg
from sqlalchemy.exc import DBAPIError

from app.domain.transactions import Conflict

log = logging.getLogger(__name__)

CODES = {
    "owner_required": 409, "currency_locked": 409, "txn_shape": 422, "category_kind": 422,
    "budget_expense_only": 422, "no_rate": 409, "setup_invalid": 403, "invite_invalid": 403,
    "invite_required": 403, "reset_invalid": 403, "admin_only": 403, "admin_self": 409, "not_found": 404, "job_running": 409, "already_restored": 409, "restore_expired": 409, "restore_changed": 409, "invalid_timezone": 422,
    "person_account": 409, "installment_invalid": 422,
    "transfer_currency": 422, "recurring_paid": 409, "recurring_limit": 409, "creator_left": 409,
    "ai_confirm_required": 422, "ai_own_keys_off": 409, "ai_models_required": 409, "ai_limit": 429,
    "mcp_off": 409, "mcp_request_invalid": 400, "mcp_books_invalid": 422, "mcp_confirm_required": 422, "rate_limited": 429,
}
UNIQUE = {
    "users_username_key": "username_taken",
    "accounts_book_id_name_key": "name_taken",
    "categories_book_id_parent_id_name_key": "name_taken",
    "budgets_category_id_period_key": "budget_exists",
    "budgets_all_spending_period": "budget_exists",
    "contacts_book_id_name_key": "name_taken",
    "ai_providers_name_key": "name_taken",
    "books_pkey": "conflict",              # a client id already used for someone else's book
    "accounts_pkey": "conflict",
    "installment_plans_transaction_id_key": "installment_exists",
    "transactions_recurring_due_key": "recurring_paid",
    "calendar_feeds_book_id_user_id_key": "conflict",     # two links made at once
}


def error(status: int, code: str) -> JSONResponse:
    return JSONResponse({"detail": code}, status_code=status)


def _from_db(exc: DBAPIError) -> JSONResponse:
    orig = exc.orig
    if isinstance(orig, pg.RaiseException):
        code = str(orig.diag.message_primary or "").split(":", 1)[0]
        if code in CODES:
            return error(CODES[code], code)
    if isinstance(orig, pg.UniqueViolation) and orig.diag.constraint_name in UNIQUE:
        return error(409, UNIQUE[orig.diag.constraint_name])
    if isinstance(orig, pg.InsufficientPrivilege):          # includes row-level security refusals
        return error(403, "forbidden")
    if isinstance(orig, (pg.ForeignKeyViolation, pg.CheckViolation, pg.NotNullViolation,
                         pg.InvalidTextRepresentation, pg.StringDataRightTruncation)):
        return error(422, "invalid")
    log.exception("unexpected database error", exc_info=exc)
    return error(500, "unexpected_error")


def install(app: FastAPI) -> None:
    @app.exception_handler(DBAPIError)
    async def db_error(request: Request, exc: DBAPIError):
        return _from_db(exc)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        # Same shape as every other error; the details are for developers.
        log.info("invalid request: %s", [(e["loc"], e["type"]) for e in exc.errors()])     # not the input: a password
        return error(422, "invalid")

    @app.exception_handler(Conflict)
    async def conflict(request: Request, exc: Conflict):
        return error(409, "conflict")
