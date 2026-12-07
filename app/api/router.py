"""Aggregate API router."""

from fastapi import APIRouter

from app.api.routes import ecommerce, health, oss, scholar

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(oss.router)
api_router.include_router(scholar.router)
api_router.include_router(ecommerce.router)
