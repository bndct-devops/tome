"""Bedtime and the answers of the reader's "One more chapter" card.

``router`` holds the routes of the web and the apps (``/api/reading/...``),
``plugin_router`` the ones the KOReader plugin calls with its key
(``/api/tome-sync/...``).
"""
from fastapi import APIRouter

router = APIRouter(tags=["reading"])
plugin_router = APIRouter(tags=["tome-sync"])
