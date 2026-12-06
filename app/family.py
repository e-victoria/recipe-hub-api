import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import models, schemas
from app.auth import CurrentUser
from app.db import get_session

router = APIRouter(prefix="/family", tags=["family"])

SessionDep = Annotated[Session, Depends(get_session)]


def find_member(session: Session, user: models.User, member_id: uuid.UUID) -> models.FamilyMember:
    member = session.scalars(
        select(models.FamilyMember).where(
            models.FamilyMember.id == member_id, models.FamilyMember.owner_id == user.id
        )
    ).one_or_none()
    if member is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="family member not found")
    return member


def member_out(member: models.FamilyMember) -> schemas.FamilyMember:
    return schemas.FamilyMember.model_validate(member)


@router.get("", response_model=list[schemas.FamilyMember], status_code=status.HTTP_200_OK)
def list_family(session: SessionDep, user: CurrentUser) -> list[schemas.FamilyMember]:
    """Family members, by name then id."""
    members = session.scalars(
        select(models.FamilyMember)
        .where(models.FamilyMember.owner_id == user.id)
        .order_by(models.FamilyMember.name, models.FamilyMember.id)
    ).all()
    return [member_out(member) for member in members]


@router.post("", response_model=schemas.FamilyMember, status_code=status.HTTP_201_CREATED)
def create_member(
    body: schemas.FamilyMemberWrite, session: SessionDep, user: CurrentUser
) -> schemas.FamilyMember:
    member = models.FamilyMember(owner_id=user.id, **body.model_dump())
    session.add(member)
    session.commit()
    return member_out(member)


@router.get("/{member_id}", response_model=schemas.FamilyMember, status_code=status.HTTP_200_OK)
def get_member(
    member_id: uuid.UUID, session: SessionDep, user: CurrentUser
) -> schemas.FamilyMember:
    return member_out(find_member(session, user, member_id))


@router.put("/{member_id}", response_model=schemas.FamilyMember, status_code=status.HTTP_200_OK)
def update_member(
    member_id: uuid.UUID,
    body: schemas.FamilyMemberWrite,
    session: SessionDep,
    user: CurrentUser,
) -> schemas.FamilyMember:
    member = find_member(session, user, member_id)
    for field, value in body.model_dump().items():
        setattr(member, field, value)
    session.commit()
    return member_out(member)


@router.delete("/{member_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_member(member_id: uuid.UUID, session: SessionDep, user: CurrentUser) -> Response:
    member = find_member(session, user, member_id)
    session.delete(member)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
