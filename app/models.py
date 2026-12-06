import enum
import uuid
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    Column,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableList
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base

# JSONB on Postgres, JSON elsewhere (tests). MutableList tracks in-place edits like .append().
StringList = MutableList.as_mutable(JSON().with_variant(JSONB(), "postgresql"))
JsonDoc = JSON().with_variant(JSONB(), "postgresql")

# Built-in labels are global (owner_id NULL). Order here is the order clients see.
BUILTIN_LABEL_KEYS = ("kids-friendly", "thermomix")


class Locale(enum.StrEnum):
    en = "en"
    ru = "ru"
    pl = "pl"


class User(Base):
    """One person's account. Family members are profiles inside it, not logins."""

    __tablename__ = "user"
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    # Stored trimmed and lowercased, so lookups are exact matches.
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    sessions: Mapped[list["UserSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class UserSession(Base):
    """A signed-in device. Only a hash of its token is stored, so a database leak can't sign in."""

    __tablename__ = "user_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship(back_populates="sessions")


class Recipe(Base):
    """Language-neutral recipe data. Text lives in RecipeTranslation."""

    __tablename__ = "recipe"
    # Slugs only need to be unique per owner: each user's URLs are their own.
    __table_args__ = (UniqueConstraint("owner_id", "slug"),)
    # Fetch server-set timestamps after INSERT and UPDATE, so they are readable after commit.
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    slug: Mapped[str] = mapped_column(String(200))
    servings: Mapped[int | None] = mapped_column(Integer)
    prep_minutes: Mapped[int | None] = mapped_column(Integer)
    cook_minutes: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    owner: Mapped[User] = relationship()
    translations: Mapped[list["RecipeTranslation"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan"
    )
    images: Mapped[list["Image"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", order_by="Image.position"
    )
    videos: Mapped[list["Video"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", order_by="Video.position"
    )
    nutrition: Mapped["RecipeNutrition | None"] = relationship(
        back_populates="recipe", cascade="all, delete-orphan", uselist=False
    )
    labels: Mapped[list["Label"]] = relationship(secondary="recipe_label", back_populates="recipes")
    comments: Mapped[list["RecipeComment"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan"
    )
    meal_plan_entries: Mapped[list["MealPlanEntry"]] = relationship(
        back_populates="recipe", cascade="all, delete-orphan"
    )


class RecipeTranslation(Base):
    __tablename__ = "recipe_translation"
    __table_args__ = (UniqueConstraint("recipe_id", "locale"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"))
    locale: Mapped[Locale] = mapped_column(
        Enum(Locale, name="locale", values_callable=lambda e: [m.value for m in e])
    )
    title: Mapped[str] = mapped_column(String(300))
    description: Mapped[str | None] = mapped_column(Text)
    # Ordered lists of strings, e.g. ["200 g flour", "2 eggs"].
    ingredients: Mapped[list[str]] = mapped_column(StringList, default=list)
    steps: Mapped[list[str]] = mapped_column(StringList, default=list)

    recipe: Mapped[Recipe] = relationship(back_populates="translations")


class Image(Base):
    """Metadata for an object in S3. The bytes never touch the database."""

    __tablename__ = "image"
    __table_args__ = (Index("ix_image_recipe_id_position", "recipe_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"))
    # Display order; the lowest is the cover. Not unique, so reordering needs no swaps.
    position: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    recipe: Mapped[Recipe] = relationship(back_populates="images")


class Video(Base):
    """Metadata for an object in S3, like Image."""

    __tablename__ = "video"
    __table_args__ = (Index("ix_video_recipe_id_position", "recipe_id", "position"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"))
    position: Mapped[int] = mapped_column(Integer, default=0)
    storage_key: Mapped[str] = mapped_column(String(500), unique=True)
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    recipe: Mapped[Recipe] = relationship(back_populates="videos")


class RecipeNutrition(Base):
    """Language-neutral amounts. One row per recipe; deleted with the recipe."""

    __tablename__ = "recipe_nutrition"

    recipe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recipe.id", ondelete="CASCADE"), primary_key=True
    )
    # "serving" when the numbers are for one serving, "recipe" when they are for the whole dish.
    basis: Mapped[str] = mapped_column(String(20))
    # "manual" when a person saved them, "estimated" when the assistant did. Stored rows are manual.
    source: Mapped[str] = mapped_column(String(20))
    calories_kcal: Mapped[int | None] = mapped_column(Integer)
    protein_g: Mapped[float | None] = mapped_column(Float)
    fat_g: Mapped[float | None] = mapped_column(Float)
    carbohydrate_g: Mapped[float | None] = mapped_column(Float)
    fiber_g: Mapped[float | None] = mapped_column(Float)
    micronutrients: Mapped[list[dict[str, object]]] = mapped_column(JsonDoc, default=list)

    recipe: Mapped[Recipe] = relationship(back_populates="nutrition")


class Label(Base):
    """A built-in label (owner_id NULL) or a custom label belonging to one user."""

    __tablename__ = "label"
    __table_args__ = (
        Index(
            "uq_label_builtin_key",
            "key",
            unique=True,
            sqlite_where=text("owner_id IS NULL"),
            postgresql_where=text("owner_id IS NULL"),
        ),
        Index(
            "uq_label_owner_key",
            "owner_id",
            "key",
            unique=True,
            sqlite_where=text("owner_id IS NOT NULL"),
            postgresql_where=text("owner_id IS NOT NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(String(180))
    # Custom display name. Built-ins leave this NULL; the web app translates label.builtin.{key}.
    name: Mapped[str | None] = mapped_column(String(100))

    recipes: Mapped[list[Recipe]] = relationship(secondary="recipe_label", back_populates="labels")


recipe_label = Table(
    "recipe_label",
    Base.metadata,
    Column("recipe_id", Uuid, ForeignKey("recipe.id", ondelete="CASCADE"), primary_key=True),
    Column("label_id", Uuid, ForeignKey("label.id", ondelete="CASCADE"), primary_key=True),
)


class RecipeComment(Base):
    """A personal note on the owner's own recipe."""

    __tablename__ = "recipe_comment"
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    recipe_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("recipe.id", ondelete="CASCADE"), index=True
    )
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    recipe: Mapped[Recipe] = relationship(back_populates="comments")


class FamilyMember(Base):
    """A person the account cooks for. Not a login."""

    __tablename__ = "family_member"
    __mapper_args__ = {"eager_defaults": True}

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("user.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    preferences: Mapped[str | None] = mapped_column(Text)
    daily_calories: Mapped[int | None] = mapped_column(Integer)
    health_conditions: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    meal_plan_entries: Mapped[list["MealPlanEntry"]] = relationship(
        back_populates="member", cascade="all, delete-orphan"
    )


class MealPlanEntry(Base):
    """One dish for one family member in one slot of one day."""

    __tablename__ = "meal_plan_entry"
    __table_args__ = (
        UniqueConstraint("member_id", "day", "slot", name="uq_meal_plan_entry_member_day_slot"),
        Index("ix_meal_plan_entry_owner_day", "owner_id", "day"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("user.id", ondelete="CASCADE"))
    member_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("family_member.id", ondelete="CASCADE"))
    recipe_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("recipe.id", ondelete="CASCADE"))
    day: Mapped[date] = mapped_column(Date)
    # breakfast, lunch, dinner or snack. Stored as text, not a database enum.
    slot: Mapped[str] = mapped_column(String(20))
    servings: Mapped[int | None] = mapped_column(Integer)

    member: Mapped[FamilyMember] = relationship(back_populates="meal_plan_entries")
    recipe: Mapped[Recipe] = relationship(back_populates="meal_plan_entries")
