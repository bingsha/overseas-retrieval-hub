"""Aggregate API router."""

from fastapi import APIRouter

from app.api.routes import ecommerce, health, meta, oss, scholar, web

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(meta.router)
api_router.include_router(oss.router)
api_router.include_router(scholar.router)
api_router.include_router(ecommerce.router)
api_router.include_router(web.router)
