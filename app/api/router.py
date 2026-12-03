"""Aggregate API router."""

from fastapi import APIRouter

from app.api.routes import health, oss

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(oss.router)
