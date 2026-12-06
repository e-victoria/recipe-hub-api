import uuid
from collections.abc import Iterable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import models, schemas
from app.auth import CurrentUser
from app.db import get_session
from app.slugs import slugify

router = APIRouter(prefix="/labels", tags=["labels"])

SessionDep = Annotated[Session, Depends(get_session)]


def ensure_builtin_labels(session: Session) -> None:
    """Insert any missing built-in labels. Safe to call on every read or write.

    Tests build the schema with create_all, which does not seed rows, so the rows have to
    appear here as well as in the migration. A second request that loses the race rolls back
    and reads the rows the winner inserted.
    """
    existing = set(
        session.scalars(select(models.Label.key).where(models.Label.owner_id.is_(None))).all()
    )
    missing = [key for key in models.BUILTIN_LABEL_KEYS if key not in existing]
    if not missing:
        return
    for key in missing:
        session.add(models.Label(owner_id=None, key=key, name=None))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()


def label_out(label: models.Label) -> schemas.Label:
    return schemas.Label(
        id=label.id, key=label.key, name=label.name, builtin=label.owner_id is None
    )


def labels_out(labels: Iterable[models.Label]) -> list[schemas.Label]:
    """Built-ins in their fixed key order, then custom labels by name."""

    def sort_key(label: models.Label) -> tuple[int, int, str, str]:
        if label.owner_id is None and label.key in models.BUILTIN_LABEL_KEYS:
            return (0, models.BUILTIN_LABEL_KEYS.index(label.key), "", "")
        return (1, len(models.BUILTIN_LABEL_KEYS), label.name or "", str(label.id))

    return [label_out(label) for label in sorted(labels, key=sort_key)]


def labels_for_ids(
    session: Session, user: models.User, label_ids: list[uuid.UUID]
) -> list[models.Label]:
    """The labels a recipe may use: built-ins and this user's own. Duplicates are dropped.

    An unknown id or someone else's custom label is a 422, not a 404: the recipe itself
    was found, and the list of ids is what is wrong.
    """
    ensure_builtin_labels(session)
    unique = list(dict.fromkeys(label_ids))
    if not unique:
        return []
    found = session.scalars(select(models.Label).where(models.Label.id.in_(unique))).all()
    by_id = {label.id: label for label in found}
    if len(by_id) != len(unique) or any(
        label.owner_id not in (None, user.id) for label in by_id.values()
    ):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="unknown label")
    return [by_id[label_id] for label_id in unique]


@router.get("", response_model=list[schemas.Label], status_code=status.HTTP_200_OK)
def list_labels(session: SessionDep, user: CurrentUser) -> list[schemas.Label]:
    """Built-in labels, then this user's custom labels."""
    ensure_builtin_labels(session)
    rows = session.scalars(
        select(models.Label).where(
            or_(models.Label.owner_id.is_(None), models.Label.owner_id == user.id)
        )
    ).all()
    return labels_out(rows)


@router.post("", response_model=schemas.Label, status_code=status.HTTP_201_CREATED)
def create_label(
    body: schemas.LabelCreate, session: SessionDep, user: CurrentUser
) -> schemas.Label:
    """A custom label. The key is the slug of the name, and it must be new for this user."""
    ensure_builtin_labels(session)
    key = slugify(body.name)
    if key in models.BUILTIN_LABEL_KEYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists")
    taken = session.scalars(
        select(models.Label).where(models.Label.owner_id == user.id, models.Label.key == key)
    ).one_or_none()
    if taken is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists")
    label = models.Label(owner_id=user.id, key=key, name=body.name)
    session.add(label)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists"
        ) from None
    return label_out(label)


@router.put("/{label_id}", response_model=schemas.Label, status_code=status.HTTP_200_OK)
def rename_label(
    label_id: uuid.UUID, body: schemas.LabelCreate, session: SessionDep, user: CurrentUser
) -> schemas.Label:
    """Rename one of this user's custom labels. A built-in, or someone else's, is a 404."""
    label = session.scalars(
        select(models.Label).where(models.Label.id == label_id, models.Label.owner_id == user.id)
    ).one_or_none()
    if label is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="label not found")
    key = slugify(body.name)
    if key in models.BUILTIN_LABEL_KEYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists")
    if key != label.key:
        taken = session.scalars(
            select(models.Label).where(models.Label.owner_id == user.id, models.Label.key == key)
        ).one_or_none()
        if taken is not None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists"
            )
    label.name = body.name
    label.key = key
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="label already exists"
        ) from None
    return label_out(label)


@router.delete("/{label_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_label(label_id: uuid.UUID, session: SessionDep, user: CurrentUser) -> Response:
    """Delete one of this user's custom labels. A built-in, or someone else's, is a 404."""
    label = session.scalars(
        select(models.Label).where(models.Label.id == label_id, models.Label.owner_id == user.id)
    ).one_or_none()
    if label is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="label not found")
    # Drop the links here too: SQLite tests don't enforce foreign keys, and the row should go
    # even when the database cascade hasn't run yet.
    session.execute(delete(models.recipe_label).where(models.recipe_label.c.label_id == label.id))
    session.delete(label)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
