import uuid
from datetime import date, datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from app.models import Locale
from app.storage import MAX_IMAGE_BYTES, MAX_VIDEO_BYTES

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Minutes = Annotated[int, Field(ge=0)]
Pixels = Annotated[int, Field(ge=1)]
# Keep in step with IMAGE_CONTENT_TYPES and VIDEO_CONTENT_TYPES in app/storage.py.
ImageContentType = Literal["image/jpeg", "image/png", "image/webp"]
VideoContentType = Literal["video/mp4", "video/webm"]


# Bounds on what one assistant request may carry, which also bounds what it costs.
MAX_LIST_ITEMS = 200
Line = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
AssistantRequestText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)
]


def _blank_to_none(value: object) -> object:
    return None if isinstance(value, str) and not value.strip() else value


# A form field left empty arrives as "" and means "no description".
OptionalText = Annotated[Text | None, BeforeValidator(_blank_to_none)]


class RecipeTranslationIn(BaseModel):
    # Reject unknown fields so a misspelled one fails loudly instead of being dropped.
    model_config = ConfigDict(extra="forbid")

    locale: Locale
    title: Title
    description: OptionalText = None
    ingredients: list[Text] = []
    steps: list[Text] = []


class RecipeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servings: Annotated[int, Field(ge=1)] | None = None
    prep_minutes: Minutes | None = None
    cook_minutes: Minutes | None = None
    translations: Annotated[list[RecipeTranslationIn], Field(min_length=1)]

    @field_validator("translations")
    @classmethod
    def one_per_locale(cls, value: list[RecipeTranslationIn]) -> list[RecipeTranslationIn]:
        locales = [t.locale for t in value]
        if len(set(locales)) != len(locales):
            # A stable error type clients can map to a translated message.
            raise PydanticCustomError("duplicate_locale", "each locale may appear only once")
        return value


class IngredientsUpdate(BaseModel):
    """Replaces the ingredient list of the recipe's text in `locale`."""

    model_config = ConfigDict(extra="forbid")

    locale: Locale
    ingredients: Annotated[list[Text], Field(max_length=MAX_LIST_ITEMS)]


class RecipeUpdate(BaseModel):
    """Replaces the servings and times, and the text of one existing locale.

    The slug stays as it is, so links keep working. A locale the recipe does not
    have yet is refused; this does not add a translation.
    """

    model_config = ConfigDict(extra="forbid")

    servings: Annotated[int, Field(ge=1)] | None
    prep_minutes: Minutes | None
    cook_minutes: Minutes | None
    translation: RecipeTranslationIn


class RecipeTranslationOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    locale: Locale
    title: str
    description: str | None
    ingredients: list[str]
    steps: list[str]


class Recipe(BaseModel):
    """A recipe with every translation it has."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    slug: str
    servings: int | None
    prep_minutes: int | None
    cook_minutes: int | None
    created_at: datetime
    updated_at: datetime
    translations: list[RecipeTranslationOut]


class RecipeImage(BaseModel):
    """`url` is presigned and expires; fetch the recipe again for a fresh one."""

    id: uuid.UUID
    url: str
    content_type: str
    width: int | None
    height: int | None


NutrientCode = Literal[
    "sodium_mg",
    "potassium_mg",
    "calcium_mg",
    "iron_mg",
    "vitamin_a_ug",
    "vitamin_c_mg",
    "vitamin_d_ug",
]
Grams = Annotated[float, Field(ge=0)]
NutritionBasis = Literal["serving", "recipe"]
NutritionSource = Literal["manual", "estimated"]


class Micronutrient(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: NutrientCode
    amount: Grams


def _unique_nutrients(value: list[Micronutrient]) -> list[Micronutrient]:
    codes = [item.code for item in value]
    if len(codes) != len(set(codes)):
        raise PydanticCustomError("duplicate_nutrient", "each nutrient may appear only once")
    return value


class Nutrition(BaseModel):
    """Amounts for one serving, or for the whole recipe when `basis` is "recipe"."""

    model_config = ConfigDict(extra="forbid")

    basis: NutritionBasis
    source: NutritionSource
    calories_kcal: Annotated[int, Field(ge=0)] | None = None
    protein_g: Grams | None = None
    fat_g: Grams | None = None
    carbohydrate_g: Grams | None = None
    fiber_g: Grams | None = None
    micronutrients: list[Micronutrient] = []

    @field_validator("micronutrients")
    @classmethod
    def one_each(cls, value: list[Micronutrient]) -> list[Micronutrient]:
        return _unique_nutrients(value)


class NutritionUpdate(BaseModel):
    """Replaces a recipe's nutrition. The saved source is always manual."""

    model_config = ConfigDict(extra="forbid")

    basis: NutritionBasis
    calories_kcal: Annotated[int, Field(ge=0)] | None = None
    protein_g: Grams | None = None
    fat_g: Grams | None = None
    carbohydrate_g: Grams | None = None
    fiber_g: Grams | None = None
    micronutrients: list[Micronutrient] = []

    @field_validator("micronutrients")
    @classmethod
    def one_each(cls, value: list[Micronutrient]) -> list[Micronutrient]:
        return _unique_nutrients(value)


class Label(BaseModel):
    """`name` is null for a built-in; the web app translates `label.builtin.{key}`."""

    id: uuid.UUID
    key: str
    name: str | None
    builtin: bool


class RecipeSummary(BaseModel):
    """A recipe for lists, in one locale. `locale` says which one the text is in."""

    id: uuid.UUID
    slug: str
    locale: Locale
    title: str
    description: str | None
    servings: int | None
    prep_minutes: int | None
    cook_minutes: int | None
    created_at: datetime
    # The first image, or null when the recipe has none.
    cover: RecipeImage | None
    nutrition: Nutrition | None
    labels: list[Label]


class RecipeVideo(BaseModel):
    """`url` is presigned and expires; fetch the recipe again for a fresh one."""

    id: uuid.UUID
    url: str
    content_type: str


class ImageUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_type: ImageContentType
    size_bytes: Annotated[int, Field(ge=1, le=MAX_IMAGE_BYTES)]


class VideoUploadRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    content_type: VideoContentType
    size_bytes: Annotated[int, Field(ge=1, le=MAX_VIDEO_BYTES)]


class MediaUpload(BaseModel):
    """PUT the file to `upload_url` with the same Content-Type, then confirm `storage_key`."""

    storage_key: str
    upload_url: str


class ImageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    storage_key: str
    width: Pixels | None = None
    height: Pixels | None = None


class VideoCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    storage_key: str


class MediaOrder(BaseModel):
    """Every image or video of one recipe, once, in display order. The first image is the cover."""

    model_config = ConfigDict(extra="forbid")

    ids: list[uuid.UUID]

    @field_validator("ids")
    @classmethod
    def once_each(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(value) != len(set(value)):
            raise ValueError("duplicate id")
        return value


class RecipeDetail(BaseModel):
    """A full recipe in one locale. `locale` says which one the text is in."""

    id: uuid.UUID
    slug: str
    locale: Locale
    title: str
    description: str | None
    ingredients: list[str]
    steps: list[str]
    servings: int | None
    prep_minutes: int | None
    cook_minutes: int | None
    created_at: datetime
    updated_at: datetime
    # In display order; the first image is the cover.
    images: list[RecipeImage]
    videos: list[RecipeVideo]
    nutrition: Nutrition | None
    labels: list[Label]


# Assistant


class IngredientAdviceRequest(BaseModel):
    """An ingredient list as it stands in the editor, and what the user wants done to it."""

    model_config = ConfigDict(extra="forbid")

    # The language the recipe is written in; proposed ingredients come back in it.
    locale: Locale
    # The language of the app, for `reply` and each `reason`.
    reply_locale: Locale
    title: Title | None = None
    servings: Annotated[int, Field(ge=1)] | None = None
    ingredients: Annotated[list[Line], Field(max_length=MAX_LIST_ITEMS)]
    steps: Annotated[list[Line], Field(max_length=MAX_LIST_ITEMS)] = []
    request: AssistantRequestText


class IngredientChange(BaseModel):
    """One proposed edit. `index` is a 0-based position in the requested `ingredients`.

    - `replace`: put `ingredient` at `index`.
    - `remove`: drop the ingredient at `index`; `ingredient` is null.
    - `add`: insert `ingredient` after `index`, or at the end when `index` is null.
    """

    action: Literal["replace", "add", "remove"]
    index: int | None
    ingredient: str | None
    reason: str


class IngredientAdvice(BaseModel):
    """`reply` is a short answer for the user; `changes` may be empty."""

    reply: str
    changes: list[IngredientChange]


# Accounts

# Deliberately loose: the only real check is sending mail to it, which comes with verification.
Email = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, to_lower=True, max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
    ),
]
# Not stripped: spaces are part of a password. The cap keeps hashing cheap to refuse.
NewPassword = Annotated[str, StringConstraints(min_length=8, max_length=128)]
Password = Annotated[str, StringConstraints(min_length=1, max_length=128)]


class RegisterRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    password: NewPassword


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    email: Email
    password: Password


class User(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    created_at: datetime


class AuthSession(BaseModel):
    """Send `token` as `Authorization: Bearer <token>` until `expires_at`."""

    token: str
    expires_at: datetime
    user: User


# Labels, comments, portions


class LabelCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class RecipeLabelsUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label_ids: list[uuid.UUID]


Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
OptionalNote = Annotated[Note | None, BeforeValidator(_blank_to_none)]


class CommentCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    body: Note


class RecipeComment(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    body: str
    created_at: datetime


class ServingsChange(BaseModel):
    model_config = ConfigDict(extra="forbid")

    servings: Annotated[int, Field(ge=1)]


# Assistant: nutrition, import, invent


class NutritionEstimateRequest(BaseModel):
    """The recipe as it stands in the editor. Nothing is saved."""

    model_config = ConfigDict(extra="forbid")

    locale: Locale
    title: Title
    servings: Annotated[int, Field(ge=1)] | None = None
    ingredients: Annotated[list[Line], Field(max_length=MAX_LIST_ITEMS)]


class RecipeDraft(BaseModel):
    """A recipe for the form to fill in. The assistant has not saved it."""

    title: str
    description: str | None
    servings: int | None
    prep_minutes: int | None
    cook_minutes: int | None
    ingredients: list[str]
    steps: list[str]


ImportText = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000)
]
ImportURL = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class RecipeImportRequest(BaseModel):
    """Exactly one of `text` or `url`. A url is fetched and then parsed; nothing is saved."""

    model_config = ConfigDict(extra="forbid")

    locale: Locale
    text: ImportText | None = None
    url: ImportURL | None = None

    @model_validator(mode="after")
    def one_source(self) -> "RecipeImportRequest":
        if (self.text is None) == (self.url is None):
            raise PydanticCustomError("import_source", "provide text or a url, not both")
        if self.url is not None:
            parts = urlsplit(self.url)
            if parts.scheme not in {"http", "https"} or not parts.hostname:
                raise PydanticCustomError("import_url", "url must be http or https")
        return self


class RecipeInventRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: Locale
    request: AssistantRequestText


# Family and meal plan

PersonName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
DailyCalories = Annotated[int, Field(ge=0, le=20_000)]
MealSlot = Literal["breakfast", "lunch", "dinner", "snack"]


class FamilyMemberWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: PersonName
    preferences: OptionalNote = None
    daily_calories: DailyCalories | None = None
    health_conditions: OptionalNote = None


class FamilyMember(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    preferences: str | None
    daily_calories: int | None
    health_conditions: str | None
    created_at: datetime


class MealPlanCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    member_id: uuid.UUID
    recipe_slug: str
    day: date
    slot: MealSlot
    servings: Annotated[int, Field(ge=1)] | None = None


class MealPlanUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    recipe_slug: str
    day: date
    slot: MealSlot
    servings: Annotated[int, Field(ge=1)] | None = None
    # Omitted keeps the person this meal is already planned for.
    member_id: uuid.UUID | None = None


class MealPlanEntry(BaseModel):
    id: uuid.UUID
    member_id: uuid.UUID
    recipe_id: uuid.UUID
    recipe_slug: str
    recipe_title: str
    day: date
    slot: MealSlot
    servings: int | None
