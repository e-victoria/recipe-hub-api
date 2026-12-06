import uuid
from collections.abc import Container, Iterable
from fractions import Fraction
from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app import models, schemas
from app.assistant import (
    AssistantUnavailable,
    NutritionAssistant,
    get_nutrition_assistant,
    to_nutrition,
)
from app.auth import CurrentUser
from app.db import get_session
from app.labels import labels_for_ids, labels_out
from app.portions import scale_ingredients
from app.ratelimit import RateLimits, get_rate_limits
from app.slugs import slugify
from app.storage import (
    IMAGE_CONTENT_TYPES,
    MAX_IMAGE_BYTES,
    MAX_VIDEO_BYTES,
    VIDEO_CONTENT_TYPES,
    ImageStorage,
    StoredObject,
    get_storage,
    image_key,
    video_key,
)

router = APIRouter(prefix="/recipes", tags=["recipes"])

NutritionDep = Annotated[NutritionAssistant | None, Depends(get_nutrition_assistant)]
LimitsDep = Annotated[RateLimits, Depends(get_rate_limits)]

SessionDep = Annotated[Session, Depends(get_session)]
StorageDep = Annotated[ImageStorage, Depends(get_storage)]

# A concurrent create can take the slug between our check and our commit; retry that many times.
SLUG_ATTEMPTS = 3

# Clients put slugs after /recipes/, so a slug must not equal a fixed page there.
RESERVED_SLUGS = {"new"}


class Localized(Protocol):
    locale: models.Locale


def pick_translation[T: Localized](translations: Iterable[T], locale: models.Locale) -> T:
    """The requested locale, else English, else the first in locale order (en, ru, pl)."""
    by_locale = {t.locale: t for t in translations}
    for candidate in (locale, models.Locale.en, *models.Locale):
        if candidate in by_locale:
            return by_locale[candidate]
    raise ValueError("no translations to pick from")


def unique_slug(session: Session, owner: models.User, title: str) -> str:
    base = slugify(title)
    taken = RESERVED_SLUGS | set(
        session.scalars(
            select(models.Recipe.slug).where(
                models.Recipe.owner_id == owner.id,
                or_(models.Recipe.slug == base, models.Recipe.slug.startswith(f"{base}-")),
            )
        )
    )
    slug, n = base, 2
    while slug in taken:
        slug, n = f"{base}-{n}", n + 1
    return slug


def find_recipe(session: Session, owner: models.User, slug: str) -> models.Recipe:
    """The owner's recipe. Someone else's is a 404, so clients can't probe for slugs."""
    recipe = session.scalars(
        select(models.Recipe)
        .options(
            selectinload(models.Recipe.translations),
            selectinload(models.Recipe.images),
            selectinload(models.Recipe.videos),
            selectinload(models.Recipe.nutrition),
            selectinload(models.Recipe.labels),
        )
        .where(models.Recipe.owner_id == owner.id, models.Recipe.slug == slug)
    ).one_or_none()
    # A recipe with no text can't be shown, so it doesn't exist as far as clients can tell.
    if recipe is None or not recipe.translations:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="recipe not found")
    return recipe


def image_out(image: models.Image, storage: ImageStorage) -> schemas.RecipeImage:
    return schemas.RecipeImage(
        id=image.id,
        url=storage.download_url(image.storage_key),
        content_type=image.content_type,
        width=image.width,
        height=image.height,
    )


def video_out(video: models.Video, storage: ImageStorage) -> schemas.RecipeVideo:
    return schemas.RecipeVideo(
        id=video.id,
        url=storage.download_url(video.storage_key),
        content_type=video.content_type,
    )


def nutrition_out(nutrition: models.RecipeNutrition | None) -> schemas.Nutrition | None:
    if nutrition is None:
        return None
    return schemas.Nutrition(
        basis=nutrition.basis,  # type: ignore[arg-type]
        source=nutrition.source,  # type: ignore[arg-type]
        calories_kcal=nutrition.calories_kcal,
        protein_g=nutrition.protein_g,
        fat_g=nutrition.fat_g,
        carbohydrate_g=nutrition.carbohydrate_g,
        fiber_g=nutrition.fiber_g,
        micronutrients=[
            schemas.Micronutrient.model_validate(item) for item in nutrition.micronutrients
        ],
    )


def sorted_media[T: models.Image | models.Video](items: Iterable[T]) -> list[T]:
    """Display order. The relationship sorts on load; this also covers a reorder in this request."""
    return sorted(items, key=lambda item: (item.position, str(item.id)))


def detail_out(
    recipe: models.Recipe, text: models.RecipeTranslation, storage: ImageStorage
) -> schemas.RecipeDetail:
    return schemas.RecipeDetail(
        id=recipe.id,
        slug=recipe.slug,
        locale=text.locale,
        title=text.title,
        description=text.description,
        ingredients=text.ingredients,
        steps=text.steps,
        servings=recipe.servings,
        prep_minutes=recipe.prep_minutes,
        cook_minutes=recipe.cook_minutes,
        created_at=recipe.created_at,
        updated_at=recipe.updated_at,
        images=[image_out(image, storage) for image in sorted_media(recipe.images)],
        videos=[video_out(video, storage) for video in sorted_media(recipe.videos)],
        nutrition=nutrition_out(recipe.nutrition),
        labels=labels_out(recipe.labels),
    )


def uploaded_object(
    storage: ImageStorage,
    recipe: models.Recipe,
    key: str,
    content_types: Container[str],
    max_bytes: int,
) -> StoredObject:
    """Check the stored object itself: a signed URL can't limit what is uploaded through it."""
    stored = storage.head(key) if key.startswith(f"recipes/{recipe.id}/") else None
    if stored is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="upload not found")
    if stored.content_type not in content_types:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="wrong file type")
    if stored.size_bytes > max_bytes:
        storage.delete(key)
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, detail="file too large")
    return stored


def next_position(media: Iterable[models.Image | models.Video]) -> int:
    return max((item.position for item in media), default=-1) + 1


def commit_media(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, detail="upload already added") from None


@router.get("", response_model=list[schemas.RecipeSummary], status_code=status.HTTP_200_OK)
def list_recipes(
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    label: Annotated[uuid.UUID | None, Query()] = None,
) -> list[schemas.RecipeSummary]:
    """Recipes, newest first, with text in `locale` where a translation exists.

    `label` keeps only recipes that carry that label. An unknown id, or another user's
    custom label, yields an empty list rather than an error.
    """
    if label is not None:
        chosen = session.get(models.Label, label)
        if chosen is None or (chosen.owner_id is not None and chosen.owner_id != user.id):
            return []
    recipes = session.scalars(
        select(models.Recipe)
        .options(
            selectinload(models.Recipe.translations),
            selectinload(models.Recipe.images),
            selectinload(models.Recipe.nutrition),
            selectinload(models.Recipe.labels),
        )
        # A recipe with no text can't be listed; skip it in SQL so paging stays exact.
        .where(
            models.Recipe.owner_id == user.id,
            models.Recipe.translations.any(),
            *([models.Recipe.labels.any(models.Label.id == label)] if label is not None else []),
        )
        .order_by(models.Recipe.created_at.desc(), models.Recipe.id)
        .limit(limit)
        .offset(offset)
    )
    summaries = []
    for recipe in recipes:
        text = pick_translation(recipe.translations, locale)
        summaries.append(
            schemas.RecipeSummary(
                id=recipe.id,
                slug=recipe.slug,
                locale=text.locale,
                title=text.title,
                description=text.description,
                servings=recipe.servings,
                prep_minutes=recipe.prep_minutes,
                cook_minutes=recipe.cook_minutes,
                created_at=recipe.created_at,
                cover=image_out(sorted_media(recipe.images)[0], storage) if recipe.images else None,
                nutrition=nutrition_out(recipe.nutrition),
                labels=labels_out(recipe.labels),
            )
        )
    return summaries


@router.get("/{slug}", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK)
def get_recipe(
    slug: str,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """One recipe with its media, with text in `locale` where a translation exists."""
    recipe = find_recipe(session, user, slug)
    return detail_out(recipe, pick_translation(recipe.translations, locale), storage)


@router.put("/{slug}", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK)
def update_recipe(
    slug: str,
    body: schemas.RecipeUpdate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.RecipeDetail:
    """Replace the servings and times, and the text in one locale. The slug stays put."""
    recipe = find_recipe(session, user, slug)
    text = next((t for t in recipe.translations if t.locale == body.translation.locale), None)
    if text is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="translation not found")
    recipe.servings = body.servings
    recipe.prep_minutes = body.prep_minutes
    recipe.cook_minutes = body.cook_minutes
    text.title = body.translation.title
    text.description = body.translation.description
    text.ingredients = list(body.translation.ingredients)
    text.steps = list(body.translation.steps)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, text, storage)


@router.delete("/{slug}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
def delete_recipe(
    slug: str, session: SessionDep, storage: StorageDep, user: CurrentUser
) -> Response:
    """Delete this recipe and the files stored for it."""
    recipe = find_recipe(session, user, slug)
    keys = [image.storage_key for image in recipe.images]
    keys += [video.storage_key for video in recipe.videos]
    session.delete(recipe)
    session.commit()
    for key in keys:
        storage.delete(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{slug}/ingredients", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK
)
def replace_ingredients(
    slug: str,
    body: schemas.IngredientsUpdate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.RecipeDetail:
    """Replace the ingredient list of the recipe's text in `locale`; other locales are untouched."""
    recipe = find_recipe(session, user, slug)
    text = next((t for t in recipe.translations if t.locale == body.locale), None)
    if text is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="translation not found")
    text.ingredients = list(body.ingredients)
    # The list lives on the translation row, so mark the recipe itself as changed too.
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, text, storage)


@router.post("", response_model=schemas.Recipe, status_code=status.HTTP_201_CREATED)
def create_recipe(
    body: schemas.RecipeCreate, session: SessionDep, user: CurrentUser
) -> schemas.Recipe:
    # Same rule as the English list, so the slug matches the title shown there.
    slug_source = pick_translation(body.translations, models.Locale.en)
    for _ in range(SLUG_ATTEMPTS):
        recipe = models.Recipe(
            owner_id=user.id,
            slug=unique_slug(session, user, slug_source.title),
            servings=body.servings,
            prep_minutes=body.prep_minutes,
            cook_minutes=body.cook_minutes,
            translations=[models.RecipeTranslation(**t.model_dump()) for t in body.translations],
        )
        session.add(recipe)
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            continue
        return schemas.Recipe.model_validate(recipe)
    raise HTTPException(status.HTTP_409_CONFLICT, detail="could not allocate a unique slug")


@router.post(
    "/{slug}/images/uploads",
    response_model=schemas.MediaUpload,
    status_code=status.HTTP_201_CREATED,
)
def start_image_upload(
    slug: str,
    body: schemas.ImageUploadRequest,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.MediaUpload:
    """A URL to upload an image to. Add it to the recipe afterwards with POST /images."""
    key = image_key(find_recipe(session, user, slug).id, body.content_type)
    return schemas.MediaUpload(
        storage_key=key, upload_url=storage.upload_url(key, body.content_type)
    )


@router.post(
    "/{slug}/images", response_model=schemas.RecipeImage, status_code=status.HTTP_201_CREATED
)
def add_image(
    slug: str,
    body: schemas.ImageCreate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.RecipeImage:
    """Add an uploaded image after the recipe's other images."""
    recipe = find_recipe(session, user, slug)
    stored = uploaded_object(
        storage, recipe, body.storage_key, IMAGE_CONTENT_TYPES, MAX_IMAGE_BYTES
    )
    image = models.Image(
        position=next_position(recipe.images),
        storage_key=body.storage_key,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
        width=body.width,
        height=body.height,
    )
    recipe.images.append(image)
    commit_media(session)
    return image_out(image, storage)


@router.post(
    "/{slug}/videos/uploads",
    response_model=schemas.MediaUpload,
    status_code=status.HTTP_201_CREATED,
)
def start_video_upload(
    slug: str,
    body: schemas.VideoUploadRequest,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.MediaUpload:
    """A URL to upload a video to. Add it to the recipe afterwards with POST /videos."""
    key = video_key(find_recipe(session, user, slug).id, body.content_type)
    return schemas.MediaUpload(
        storage_key=key, upload_url=storage.upload_url(key, body.content_type)
    )


@router.post(
    "/{slug}/videos", response_model=schemas.RecipeVideo, status_code=status.HTTP_201_CREATED
)
def add_video(
    slug: str,
    body: schemas.VideoCreate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> schemas.RecipeVideo:
    """Add an uploaded video after the recipe's other videos."""
    recipe = find_recipe(session, user, slug)
    stored = uploaded_object(
        storage, recipe, body.storage_key, VIDEO_CONTENT_TYPES, MAX_VIDEO_BYTES
    )
    video = models.Video(
        position=next_position(recipe.videos),
        storage_key=body.storage_key,
        content_type=stored.content_type,
        size_bytes=stored.size_bytes,
    )
    recipe.videos.append(video)
    commit_media(session)
    return video_out(video, storage)


def _take_media[T: models.Image | models.Video](
    items: list[T], media_id: uuid.UUID, missing: str
) -> T:
    match = next((item for item in items if item.id == media_id), None)
    if match is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=missing)
    return match


def _order_media(items: Iterable[models.Image | models.Video], ids: list[uuid.UUID]) -> None:
    """`ids` must be exactly these items, in the new display order."""
    by_id = {item.id: item for item in items}
    if len(ids) != len(by_id) or set(ids) != set(by_id):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, detail="media order must list every item once"
        )
    for position, media_id in enumerate(ids):
        by_id[media_id].position = position


@router.delete(
    "/{slug}/images/{image_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_image(
    slug: str,
    image_id: uuid.UUID,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> Response:
    """Remove one photo and its stored file. Someone else's recipe, or a missing photo, is a 404."""
    recipe = find_recipe(session, user, slug)
    image = _take_media(list(recipe.images), image_id, "image not found")
    key = image.storage_key
    recipe.images.remove(image)
    session.commit()
    storage.delete(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{slug}/images/order", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK
)
def order_images(
    slug: str,
    body: schemas.MediaOrder,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Set the photo order. The first id becomes the cover."""
    recipe = find_recipe(session, user, slug)
    _order_media(recipe.images, body.ids)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, pick_translation(recipe.translations, locale), storage)


@router.delete(
    "/{slug}/videos/{video_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_video(
    slug: str,
    video_id: uuid.UUID,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
) -> Response:
    """Remove one video and its stored file. Someone else's recipe, or a missing video, is a 404."""
    recipe = find_recipe(session, user, slug)
    video = _take_media(list(recipe.videos), video_id, "video not found")
    key = video.storage_key
    recipe.videos.remove(video)
    session.commit()
    storage.delete(key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.put(
    "/{slug}/videos/order", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK
)
def order_videos(
    slug: str,
    body: schemas.MediaOrder,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Set the video order."""
    recipe = find_recipe(session, user, slug)
    _order_media(recipe.videos, body.ids)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, pick_translation(recipe.translations, locale), storage)


def _nutrition_empty(body: schemas.NutritionUpdate) -> bool:
    return (
        body.calories_kcal is None
        and body.protein_g is None
        and body.fat_g is None
        and body.carbohydrate_g is None
        and body.fiber_g is None
        and not body.micronutrients
    )


@router.put(
    "/{slug}/nutrition", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK
)
def replace_nutrition(
    slug: str,
    body: schemas.NutritionUpdate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Replace this recipe's nutrition. An empty body deletes it. The source is manual."""
    recipe = find_recipe(session, user, slug)
    if _nutrition_empty(body):
        recipe.nutrition = None
    else:
        values = body.model_dump()
        values["micronutrients"] = [item.model_dump() for item in body.micronutrients]
        values["source"] = "manual"
        if recipe.nutrition is None:
            recipe.nutrition = models.RecipeNutrition(**values)
        else:
            for field, value in values.items():
                setattr(recipe.nutrition, field, value)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, pick_translation(recipe.translations, locale), storage)


def _store_nutrition(recipe: models.Recipe, nutrition: schemas.Nutrition) -> None:
    values = nutrition.model_dump()
    if recipe.nutrition is None:
        recipe.nutrition = models.RecipeNutrition(**values)
        return
    for field, value in values.items():
        setattr(recipe.nutrition, field, value)


@router.post(
    "/{slug}/nutrition/estimate",
    response_model=schemas.RecipeDetail,
    status_code=status.HTTP_200_OK,
)
def estimate_stored_nutrition(
    slug: str,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    assistant: NutritionDep,
    limits: LimitsDep,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Estimate nutrition from the ingredients when this recipe has none, and save it.

    A recipe that already has nutrition is returned unchanged. So is one with no ingredients.
    The assistant being off is a 503, and nothing is written.
    """
    recipe = find_recipe(session, user, slug)
    text = pick_translation(recipe.translations, locale)
    ingredients = [line for line in text.ingredients if line.strip()]
    if recipe.nutrition is not None or not ingredients:
        return detail_out(recipe, text, storage)
    if assistant is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, detail="assistant not configured")
    key = str(user.id)
    if limits.assistant.blocked(key):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, detail="too many requests")
    limits.assistant.hit(key)
    request = schemas.NutritionEstimateRequest(
        locale=text.locale,
        title=text.title,
        servings=recipe.servings,
        ingredients=ingredients,
    )
    try:
        estimated = to_nutrition(assistant.estimate(request), recipe.servings)
    except AssistantUnavailable:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail="assistant unavailable") from None
    _store_nutrition(recipe, estimated)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, text, storage)


@router.put("/{slug}/labels", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK)
def replace_labels(
    slug: str,
    body: schemas.RecipeLabelsUpdate,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Replace the labels on this recipe. Built-ins and this user's labels are allowed."""
    recipe = find_recipe(session, user, slug)
    recipe.labels = labels_for_ids(session, user, body.label_ids)
    recipe.updated_at = func.now()
    session.commit()
    return detail_out(recipe, pick_translation(recipe.translations, locale), storage)


@router.get(
    "/{slug}/comments", response_model=list[schemas.RecipeComment], status_code=status.HTTP_200_OK
)
def list_comments(slug: str, session: SessionDep, user: CurrentUser) -> list[schemas.RecipeComment]:
    """Notes on this recipe, oldest first."""
    recipe = find_recipe(session, user, slug)
    comments = session.scalars(
        select(models.RecipeComment)
        .where(
            models.RecipeComment.recipe_id == recipe.id,
            models.RecipeComment.owner_id == user.id,
        )
        .order_by(models.RecipeComment.created_at, models.RecipeComment.id)
    ).all()
    return [schemas.RecipeComment.model_validate(comment) for comment in comments]


@router.post(
    "/{slug}/comments",
    response_model=schemas.RecipeComment,
    status_code=status.HTTP_201_CREATED,
)
def add_comment(
    slug: str, body: schemas.CommentCreate, session: SessionDep, user: CurrentUser
) -> schemas.RecipeComment:
    recipe = find_recipe(session, user, slug)
    comment = models.RecipeComment(recipe_id=recipe.id, owner_id=user.id, body=body.body)
    session.add(comment)
    session.commit()
    return schemas.RecipeComment.model_validate(comment)


@router.delete(
    "/{slug}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
def delete_comment(
    slug: str, comment_id: uuid.UUID, session: SessionDep, user: CurrentUser
) -> Response:
    """Delete one note. Someone else's recipe or note is a 404."""
    recipe = find_recipe(session, user, slug)
    comment = session.scalars(
        select(models.RecipeComment).where(
            models.RecipeComment.id == comment_id,
            models.RecipeComment.recipe_id == recipe.id,
            models.RecipeComment.owner_id == user.id,
        )
    ).one_or_none()
    if comment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="comment not found")
    session.delete(comment)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/{slug}/servings", response_model=schemas.RecipeDetail, status_code=status.HTTP_200_OK
)
def change_servings(
    slug: str,
    body: schemas.ServingsChange,
    session: SessionDep,
    storage: StorageDep,
    user: CurrentUser,
    locale: models.Locale = models.Locale.en,
) -> schemas.RecipeDetail:
    """Scale every translation's ingredient quantities from the current servings to the new ones."""
    recipe = find_recipe(session, user, slug)
    if recipe.servings is None or recipe.servings < 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, detail="servings unknown")
    text = pick_translation(recipe.translations, locale)
    if body.servings != recipe.servings:
        factor = Fraction(body.servings, recipe.servings)
        for translation in recipe.translations:
            translation.ingredients = scale_ingredients(list(translation.ingredients), factor)
        recipe.servings = body.servings
        recipe.updated_at = func.now()
        session.commit()
    return detail_out(recipe, text, storage)
