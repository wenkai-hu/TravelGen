# -*- coding: utf-8 -*-
"""聚合所有领域路由，统一挂载到 /api 前缀下。"""
from __future__ import annotations

from fastapi import APIRouter

from .routes import agent, auth, bgm, brief, generation, kb, library, projects, references, render, sessions, storyboard, voice

api_router = APIRouter(prefix="/api")

api_router.include_router(agent.router)         # /api/agent/*
api_router.include_router(sessions.router)      # /api/agent/sessions/*
api_router.include_router(auth.router)          # /api/auth/*
api_router.include_router(projects.router)      # /api/projects, /api/project-drafts
api_router.include_router(brief.router)         # /api/projects/{pid}/plan/brief
api_router.include_router(references.router)    # /api/projects/{pid}/references*
api_router.include_router(storyboard.router)    # /api/projects/{pid}/plan|storyboard|shots|segments
api_router.include_router(generation.router)    # /api/projects/{pid}/generate|regenerate, /api/tasks
api_router.include_router(voice.router)         # /api/voice-presets, /api/projects/{pid}/voice*
api_router.include_router(bgm.router)           # /api/bgm, /api/projects/{pid}/bgm*
api_router.include_router(render.router)        # /api/projects/{pid}/render*
api_router.include_router(library.router)       # /api/library/*
api_router.include_router(kb.router)            # /api/kb/search
