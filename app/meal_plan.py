import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app import models, schemas
from app.auth import CurrentUser
from app.db import get_session
from app.family import find_member
from app.recipes import find_recipe

router = APIRouter(prefix="/meal-plan", tags=["meal-plan"])

SessionDep = Annotated[Session, Depends(get_session)]

# The inclusive window a client may ask for: a month, not a year.
MAX_DAYS = 31
_SLOT_RANK = case(
    (models.MealPlanEntry.slot == "breakfast", 0),
    (models.MealPlanEntry.slot == "lunch", 1),
    (models.MealPlanEntry.slot == "dinner", 2),
    else_=3,
)


def recipe_title(recipe: models.Recipe, locale: models.Locale | None) -> str:
    """The translation in `locale` when the recipe has one, otherwise any translation."""
    if locale is not None:
        match = next((text for text in recipe.translations if text.locale == locale), None)
        if match is not None:
            return match.title
    if recipe.translations:
        return recipe.translations[0].title
    return recipe.slug


def entry_out(entry: models.MealPlanEntry, locale: models.Locale | None) -> schemas.MealPlanEntry:
    return schemas.MealPlanEntry(
        id=entry.id,
        member_id=entry.member_id,
        recipe_id=entry.recipe_id,
        recipe_slug=entry.recipe.slug,
        recipe_title=recipe_title(entry.recipe, locale),
        day=entry.day,
        slot=entry.slot,  # type: ignore[arg-type]
        servings=entry.servings,
    )


def find_entry(session: Session, user: models.User, entry_id: uuid.UUID) -> models.MealPlanEntry:
    entry = session.scalars(
        select(models.MealPlanEntry)
        .options(
            selectinload(models.MealPlanEntry.member),
            selectinload(models.MealPlanEntry.recipe).selectinload(models.Recipe.translations),
        )
        .where(models.MealPlanEntry.id == entry_id, models.MealPlanEntry.owner_id == user.id)
    ).one_or_none()
    if entry is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="meal not found")
    return entry


def check_range(start: date, end: date) -> None:
    if end < start:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="end before start")
    if (end - start).days + 1 > MAX_DAYS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="range too long")


def save_entry(session: Session, entry: models.MealPlanEntry) -> None:
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="meal already planned") from None


@router.get("", response_model=list[schemas.MealPlanEntry], status_code=status.HTTP_200_OK)
def list_meals(
    session: SessionDep,
    user: CurrentUser,
    start: date,
    end: date,
    locale: Annotated[models.Locale | None, Query()] = None,
) -> list[schemas.MealPlanEntry]:
    """Meals from `start` through `end` inclusive, at most 31 days."""
    check_range(start, end)
    entries = session.scalars(
        select(models.MealPlanEntry)
        .join(models.MealPlanEntry.member)
        .options(
            selectinload(models.MealPlanEntry.member),
            selectinload(models.MealPlanEntry.recipe).selectinload(models.Recipe.translations),
        )
        .where(
            models.MealPlanEntry.owner_id == user.id,
            models.MealPlanEntry.day >= start,
            models.MealPlanEntry.day <= end,
        )
        .order_by(
            models.MealPlanEntry.day,
            _SLOT_RANK,
            models.FamilyMember.name,
            models.MealPlanEntry.id,
        )
    ).all()
    return [entry_out(entry, locale) for entry in entries]


@router.post("", response_model=schemas.MealPlanEntry, status_code=status.HTTP_201_CREATED)
def create_meal(
    body: schemas.MealPlanCreate, session: SessionDep, user: CurrentUser
) -> schemas.MealPlanEntry:
    """Plan one dish. The same member, day and slot twice is a 409."""
    member = find_member(session, user, body.member_id)
    recipe = find_recipe(session, user, body.recipe_slug)
    entry = models.MealPlanEntry(
        owner_id=user.id,
        member_id=member.id,
        recipe_id=recipe.id,
        day=body.day,
        slot=body.slot,
        servings=body.servings,
    )
    session.add(entry)
    save_entry(session, entry)
    entry.member = member
    entry.recipe = recipe
    return entry_out(entry, None)


@router.put("/{entry_id}", response_model=schemas.MealPlanEntry, status_code=status.HTTP_200_OK)
def update_meal(
    entry_id: uuid.UUID,
    body: schemas.MealPlanUpdate,
    session: SessionDep,
    user: CurrentUser,
) -> schemas.MealPlanEntry:
    """Change the person, the dish, the day, the slot or the servings. A colliding slot is a 409."""
    entry = find_entry(session, user, entry_id)
    if body.member_id is not None:
        member = find_member(session, user, body.member_id)
        entry.member_id = member.id
        entry.member = member
    recipe = find_recipe(session, user, body.recipe_slug)
    entry.recipe_id = recipe.id
    entry.recipe = recipe
    entry.day = body.day
    entry.slot = body.slot
    entry.servings = body.servings
    save_entry(session, entry)
    return entry_out(entry, None)


@router.delete("/{entry_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_meal(entry_id: uuid.UUID, session: SessionDep, user: CurrentUser) -> Response:
    entry = find_entry(session, user, entry_id)
    session.delete(entry)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
