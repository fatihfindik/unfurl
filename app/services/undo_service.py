"""Undo tokens (SPEC §6.0/2, D-064).

After an undoable action the toast gets a token: a signed note of what to take back
(which user, which application, which events, and the values from before). Anyone
can read the note (it is only base64), but nobody can change it or make one without
SECRET_KEY, so no table is needed. A token is good for UNDO_SECONDS; the toast
itself closes after 5 seconds, the rest is room for a slow network.
"""

from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import get_settings
from app.models import User
from app.services.application_service import NOTE_FIELDS, UNDO_FIELDS

UNDO_SECONDS = 60
TOKEN_MAX_LENGTH = 4000  # two 200-character notes in Turkish still fit (D-079)
_SALT = "undo"


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key.get_secret_value(), salt=_SALT)


def make_token(
    user: User,
    application_id: int,
    event_ids: list[int],
    before: dict | None,
    created: str | None = None,
) -> str:
    """A token for taking back one action. `before` is None for "the application
    was created" (Undo deletes it); `created` is then its creation_fingerprint."""
    data = {"u": user.id, "a": application_id, "e": event_ids, "b": before, "c": created}
    return _serializer().dumps(data)


def make_change_token(
    user: User,
    application_id: int,
    event_ids: list[int],
    newest: int | None,
    fields: dict,
    extra: dict | None = None,
) -> str:
    """A version 2 token (D-079): the events to delete, the newest event id right after
    the action, {field: [before, after]} of what it changed, and the document side
    (D-080/D-082): "sent" records, locked CVs, a created copy."""
    data = {"u": user.id, "a": application_id, "e": event_ids, "n": newest, "f": fields}
    if extra:
        data["x"] = extra
    return _serializer().dumps(data)


def read_token(user: User, token: str) -> dict | None:
    """The token's note if it is signed by us, not too old and belongs to `user`;
    otherwise None. Only the known fields of the "before" note are kept."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = _serializer().loads(token, max_age=UNDO_SECONDS)
    except BadSignature:  # also covers "too old" (SignatureExpired)
        return None
    if not isinstance(data, dict) or data.get("u") != user.id:
        return None
    events = data.get("e")
    if not isinstance(events, list) or not all(isinstance(e, int) for e in events):
        return None
    if "f" in data:  # version 2 (D-079)
        fields = data.get("f")
        newest = data.get("n")
        if not isinstance(fields, dict) or not (newest is None or type(newest) is int):
            return None
        allowed = (*NOTE_FIELDS, "index")
        if not all(
            name in allowed and isinstance(pair, list) and len(pair) == 2
            for name, pair in fields.items()
        ):
            return None
        extra = data.get("x") or {}
        if not isinstance(extra, dict):
            return None
        return {
            "version": 2,
            "application_id": data.get("a"),
            "event_ids": events,
            "newest": newest,
            "fields": fields,
            "extra": extra,
        }
    before = data.get("b")
    if before is not None:
        if not isinstance(before, dict):
            return None
        before = {field: before.get(field) for field in UNDO_FIELDS}
    created = data.get("c")
    if created is not None and not isinstance(created, str):
        return None
    return {
        "version": 1,
        "application_id": data.get("a"),
        "event_ids": events,
        "before": before,
        "created": created,
    }


# --- Deletes (D-086): a separate salt, so these tokens never pass as change tokens.
_DELETE_SALT = "undo-delete"


def make_delete_token(user: User, item_id: int) -> str:
    return URLSafeTimedSerializer(
        get_settings().secret_key.get_secret_value(), salt=_DELETE_SALT
    ).dumps({"u": user.id, "d": item_id})


def read_delete_token(user: User, token: str) -> int | None:
    """The DeletedItem id of a delete token of `user`, or None."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = URLSafeTimedSerializer(
            get_settings().secret_key.get_secret_value(), salt=_DELETE_SALT
        ).loads(token, max_age=UNDO_SECONDS)
    except BadSignature:
        return None
    item_id = data.get("d") if isinstance(data, dict) else None
    if data.get("u") != user.id if isinstance(data, dict) else True:
        return None
    if type(item_id) is not int or not 0 < item_id <= 2**31 - 1:  # a database id
        return None
    return item_id


# --- Learning tasks (D-092): ticking a task off, or back on. Its own salt again.
_LEARNING_SALT = "undo-learning"


def _learning_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key.get_secret_value(), salt=_LEARNING_SALT)


def make_learning_token(user: User, task_id: int, done: bool) -> str:
    """`done` is the task's state right after the action; Undo only acts while the
    task is still in that state (compare, then write)."""
    return _learning_serializer().dumps({"u": user.id, "t": task_id, "d": done})


def read_learning_token(user: User, token: str) -> tuple[int, bool] | None:
    """(task id, state after the action) of a learning token of `user`, or None."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = _learning_serializer().loads(token, max_age=UNDO_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or data.get("u") != user.id:
        return None
    task_id, done = data.get("t"), data.get("d")
    if type(task_id) is not int or not 0 < task_id <= 2**31 - 1 or type(done) is not bool:
        return None
    return task_id, done


# --- Interview stages (D-218): deleting a stage. Its own salt again.
_STAGE_SALT = "undo-stage"


def _stage_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().secret_key.get_secret_value(), salt=_STAGE_SALT)


def make_stage_token(
    user: User, stage_id: int, target_id: int, card_ids: list[int], place: int, deleted_at: str
) -> str:
    """The deleted stage, the stage its cards went to, those cards, the old place and
    when it was deleted: Undo only takes back this delete, not a later one of the
    same stage (security review UX1-B, 2)."""
    data = {"u": user.id, "s": stage_id, "t": target_id, "c": card_ids, "p": place, "d": deleted_at}
    return _stage_serializer().dumps(data)


def read_stage_token(user: User, token: str) -> dict | None:
    """{stage_id, target_id, card_ids, place, deleted_at} of a stage token of `user`,
    or None."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = _stage_serializer().loads(token, max_age=UNDO_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or data.get("u") != user.id:
        return None

    def an_id(value) -> bool:
        return type(value) is int and 0 < value <= 2**31 - 1

    stage_id, target_id, card_ids, place = (
        data.get("s"),
        data.get("t"),
        data.get("c"),
        data.get("p"),
    )
    if not (an_id(stage_id) and an_id(target_id) and type(place) is int and 0 <= place < 100):
        return None
    if not isinstance(card_ids, list) or not all(an_id(card_id) for card_id in card_ids):
        return None
    deleted_at = data.get("d")
    if not isinstance(deleted_at, str) or len(deleted_at) > 40:
        return None
    return {
        "stage_id": stage_id,
        "target_id": target_id,
        "card_ids": card_ids,
        "place": place,
        "deleted_at": deleted_at,
    }


# --- Learning: a task moved to another day (UX1-C, D-219). Its own salt again.
_RESCHEDULE_SALT = "undo-reschedule"


def _reschedule_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        get_settings().secret_key.get_secret_value(), salt=_RESCHEDULE_SALT
    )


def make_reschedule_token(
    user: User,
    task_id: int,
    old: str,
    new: str,
    old_after: int | None = None,
    new_after: int | None = None,
) -> str:
    """The task and its date before and after the move (ISO dates). Undo puts the old
    date back only while the task still has the new one. `old_after` and `new_after`
    (UX3-A, D-227) are the ids of the task behind it before and after the move (0 =
    it was last): Undo restores the old place and refuses when the task has been
    placed again since."""
    data = {"u": user.id, "t": task_id, "o": old, "n": new}
    if old_after is not None and new_after is not None:
        data.update({"ob": old_after, "nb": new_after})
    return _reschedule_serializer().dumps(data)


def _task_id(value, *, allow_zero: bool = False) -> bool:
    low = 0 if allow_zero else 1
    return type(value) is int and low <= value <= 2**31 - 1


def read_reschedule_token(
    user: User, token: str
) -> tuple[int, str, str, int | None, int | None] | None:
    """(task id, old date, new date, old_after, new_after) of a reschedule token of
    `user`, or None. The last two are None in a token made before UX3-A."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = _reschedule_serializer().loads(token, max_age=UNDO_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or data.get("u") != user.id:
        return None
    task_id, old, new = data.get("t"), data.get("o"), data.get("n")
    if not _task_id(task_id):
        return None
    if not (isinstance(old, str) and isinstance(new, str) and len(old) == len(new) == 10):
        return None
    old_after, new_after = data.get("ob"), data.get("nb")
    if old_after is None and new_after is None:
        return task_id, old, new, None, None
    if not (_task_id(old_after, allow_zero=True) and _task_id(new_after, allow_zero=True)):
        return None
    return task_id, old, new, old_after, new_after


# --- Deleting an application (UX2-B, D-226). Its own salt again.
_APPLICATION_DELETE_SALT = "undo-application-delete"


def _application_delete_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(
        get_settings().secret_key.get_secret_value(), salt=_APPLICATION_DELETE_SALT
    )


def make_application_delete_token(
    user: User, application_id: int, index: int | None, deleted_at: str
) -> str:
    """The deleted job, its place in the column (None: archived) and when it was
    deleted: Undo takes back only this delete."""
    data = {"u": user.id, "a": application_id, "i": index, "d": deleted_at}
    return _application_delete_serializer().dumps(data)


def read_application_delete_token(user: User, token: str) -> dict | None:
    """{application_id, index, deleted_at} of a delete token of `user`, or None."""
    if not token or len(token) > TOKEN_MAX_LENGTH:
        return None
    try:
        data = _application_delete_serializer().loads(token, max_age=UNDO_SECONDS)
    except BadSignature:
        return None
    if not isinstance(data, dict) or data.get("u") != user.id:
        return None
    application_id, index, deleted_at = data.get("a"), data.get("i"), data.get("d")
    if type(application_id) is not int or not 0 < application_id <= 2**31 - 1:
        return None
    if index is not None and (type(index) is not int or not 0 <= index < 10_000):
        return None
    if not isinstance(deleted_at, str) or not 0 < len(deleted_at) <= 40:
        return None
    return {"application_id": application_id, "index": index, "deleted_at": deleted_at}
