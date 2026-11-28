# -*- coding: utf-8 -*-
"""Pydantic 请求/响应模型。"""
from .generation import GenerateSegmentsRequest, RegenerateSegmentRequest, RegenerateShotRequest
from .library import DraftPatch, ImageIds, ImagePatch, NamePatch, NewDraft
from .project import (
    Asset,
    BriefOutlinePatch,
    BriefPatch,
    BriefShotPatch,
    BriefStylePatch,
    ConfirmPlanRequest,
    ConfirmReferencesRequest,
    GenerateRequest,
    ShotReference,
)
from .render import RenderMixRequest, RenderRequest
from .storyboard import SegmentPatch, ShotPatch, StoryboardRequest
from .voice import MusicSelectionRequest, VoiceCandidateRequest, VoiceSelectionRequest

__all__ = [
    "Asset",
    "BriefOutlinePatch",
    "BriefPatch",
    "BriefShotPatch",
    "BriefStylePatch",
    "ConfirmPlanRequest",
    "ConfirmReferencesRequest",
    "GenerateRequest",
    "ShotReference",
    "GenerateSegmentsRequest",
    "RegenerateSegmentRequest",
    "RegenerateShotRequest",
    "DraftPatch",
    "ImageIds",
    "ImagePatch",
    "NamePatch",
    "NewDraft",
    "RenderMixRequest",
    "RenderRequest",
    "SegmentPatch",
    "ShotPatch",
    "StoryboardRequest",
    "MusicSelectionRequest",
    "VoiceCandidateRequest",
    "VoiceSelectionRequest",
]
