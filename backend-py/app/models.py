"""Mapeamento das tabelas criadas pelo Prisma. Os nomes seguem o banco (camelCase)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, MetaData, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from .config import settings

S = settings.db_schema


def utcnow() -> datetime:
    """O Prisma grava timestamp sem fuso, em UTC."""
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    metadata = MetaData(schema=S)


def fk(target: str) -> ForeignKey:
    return ForeignKey(f"{S}.{target}")


class Restaurant(Base):
    __tablename__ = "Restaurant"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    slug: Mapped[str] = mapped_column(String, unique=True)


class User(Base):
    __tablename__ = "User"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    username: Mapped[str] = mapped_column(String)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    password: Mapped[str] = mapped_column(String)
    role: Mapped[str] = mapped_column(String, default="WAITER")
    restaurantId: Mapped[int] = mapped_column(Integer, fk("Restaurant.id"))


class PasswordReset(Base):
    """Código de redefinição de senha enviado por email. Só o hash fica no banco."""
    __tablename__ = "PasswordReset"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    userId: Mapped[int] = mapped_column(Integer, fk("User.id"))
    codeHash: Mapped[str] = mapped_column(String(64))
    expiresAt: Mapped[datetime] = mapped_column(DateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    createdAt: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Shift(Base):
    __tablename__ = "Shift"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    startTime: Mapped[str] = mapped_column(String)
    endTime: Mapped[str] = mapped_column(String)
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))


class Table(Base):
    __tablename__ = "Table"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    number: Mapped[int] = mapped_column(Integer)
    zone: Mapped[str] = mapped_column(String, default="Salão Principal")
    status: Mapped[str] = mapped_column(String, default="free")
    shape: Mapped[str] = mapped_column(String, default="square")
    restaurantId: Mapped[int] = mapped_column(Integer, fk("Restaurant.id"))


class Cashier(Base):
    __tablename__ = "Cashier"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    openedAt: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    closedAt: Mapped[datetime | None] = mapped_column(DateTime)
    initialVal: Mapped[float] = mapped_column(Float)
    finalVal: Mapped[float | None] = mapped_column(Float)
    finalCash: Mapped[float | None] = mapped_column(Float)
    finalPix: Mapped[float | None] = mapped_column(Float)
    finalCard: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String, default="Aberto")
    operator: Mapped[str] = mapped_column(String)
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))


class Category(Base):
    __tablename__ = "Category"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    kitchen: Mapped[str | None] = mapped_column(String)
    kitchenId: Mapped[int | None] = mapped_column(Integer)
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))


class Product(Base):
    __tablename__ = "Product"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    price: Mapped[float] = mapped_column(Float)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    code: Mapped[str | None] = mapped_column(String)
    categoryId: Mapped[int | None] = mapped_column(Integer, fk("Category.id"))
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))

    category: Mapped[Category | None] = relationship(lazy="joined")


class Order(Base):
    __tablename__ = "Order"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    createdAt: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    total: Mapped[float] = mapped_column(Float)
    status: Mapped[str] = mapped_column(String, default="Finalizado")
    kitchenStatus: Mapped[str] = mapped_column(String, default="PENDING")
    tableNum: Mapped[int | None] = mapped_column(Integer)
    clientName: Mapped[str | None] = mapped_column(String)
    waiterId: Mapped[str | None] = mapped_column(String)
    paidCash: Mapped[float] = mapped_column(Float, default=0.0)
    paidPix: Mapped[float] = mapped_column(Float, default=0.0)
    paidCard: Mapped[float] = mapped_column(Float, default=0.0)
    change: Mapped[float] = mapped_column(Float, default=0.0)
    tip: Mapped[float] = mapped_column(Float, default=0.0)
    cashierId: Mapped[int | None] = mapped_column(Integer, fk("Cashier.id"))
    tableId: Mapped[int | None] = mapped_column(Integer, fk("Table.id"))
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))

    items: Mapped[list[OrderItem]] = relationship(order_by="OrderItem.id", viewonly=True)


class OrderItem(Base):
    __tablename__ = "OrderItem"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer)
    price: Mapped[float] = mapped_column(Float)
    productId: Mapped[int] = mapped_column(Integer, fk("Product.id"))
    orderId: Mapped[int] = mapped_column(Integer, fk("Order.id"))
    observation: Mapped[str | None] = mapped_column(String(140), nullable=True)

    product: Mapped[Product] = relationship(lazy="joined", innerjoin=True, viewonly=True)


class PaymentMethod(Base):
    __tablename__ = "PaymentMethod"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    type: Mapped[str] = mapped_column(String, default="CASH")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))


class Expense(Base):
    __tablename__ = "Expense"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    description: Mapped[str] = mapped_column(String)
    amount: Mapped[float] = mapped_column(Float)
    dueDate: Mapped[datetime] = mapped_column(DateTime)
    status: Mapped[str] = mapped_column(String, default="PENDING")
    category: Mapped[str] = mapped_column(String, default="OPERATIONAL")
    createdAt: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    restaurantId: Mapped[int | None] = mapped_column(Integer, fk("Restaurant.id"))


class PrintRequest(Base):
    __tablename__ = "PrintRequest"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tableNum: Mapped[int] = mapped_column(Integer)
    orderId: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String, default="pending")
    createdAt: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # Comanda em JSON, para reimprimir se o computador estava desconectado quando ela saiu.
    ticket: Mapped[str | None] = mapped_column(Text, nullable=True)
