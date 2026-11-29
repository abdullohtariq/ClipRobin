"use client";

import React, { useId } from "react";
import {
  CropPreviewResponse,
  formatWebcamPresetLabel,
  WEBCAM_PRESET_ANCHORS,
  WebcamPreset,
} from "@/src/lib/api";
import { Badge } from "./ui/badge";

export function GamingSplitCardGraphic() {
  return (
    <div className="relative aspect-[9/16] w-12 rounded-[5px] border border-zinc-700/60 bg-[#0a0a0d] flex flex-col overflow-hidden p-0.5 shadow-inner">
      {/* Upper half: Gameplay */}
      <div className="flex-1 w-full rounded-t-[3px] bg-zinc-700/85 border-x border-t border-emerald-500/40 flex items-center justify-center">
        <svg className="size-3 text-emerald-300/95" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="12" cy="12" r="6" />
          <line x1="12" y1="3" x2="12" y2="7" />
          <line x1="12" y1="17" x2="12" y2="21" />
          <line x1="3" y1="12" x2="7" y2="12" />
          <line x1="17" y1="12" x2="21" y2="12" />
        </svg>
      </div>
      {/* Center seam divider */}
      <div className="h-[1.5px] w-full bg-emerald-400/80 shrink-0" />
      {/* Lower half: Player Cam */}
      <div className="flex-1 w-full rounded-b-[3px] bg-zinc-800/90 border-x border-b border-emerald-500/40 flex items-center justify-center">
        <svg className="size-3 text-amber-300/95" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
          <circle cx="12" cy="9" r="3.5" />
          <path d="M6.5 20v-1.5a5.5 5.5 0 0 1 11 0V20" />
        </svg>
      </div>
    </div>
  );
}

export function computeClientGamingPreviewRects(
  webcamPreset: WebcamPreset,
  webcamX: number,
  webcamY: number,
  webcamZoom: number,
  cropAnchorX: number,
) {
  // Normalized 16:9 source frame (aspect = 16/9), target half aspect = 9/8
  const gameW = (9 / 8) / (16 / 9); // 81/128 = 0.6328
  const gameH = 1.0;
  const gameX = Math.max(0, Math.min(1 - gameW, (1 - gameW) * cropAnchorX));
  const gameY = 0;

  const effAnchor =
    webcamPreset !== "auto" && webcamPreset !== "custom" && webcamPreset in WEBCAM_PRESET_ANCHORS
      ? WEBCAM_PRESET_ANCHORS[webcamPreset]
      : { x: webcamX, y: webcamY };

  const clampedZoom = Math.max(1.2, Math.min(5.0, webcamZoom || 3.0));
  const camH = Math.max(0.18, Math.min(1.0, 1.0 / clampedZoom));
  const camW = Math.max(0.12, Math.min(1.0, camH * gameW));
  const camX = Math.max(0, Math.min(1 - camW, (1 - camW) * effAnchor.x));
  const camY = Math.max(0, Math.min(1 - camH, (1 - camH) * effAnchor.y));

  return {
    game: { x: gameX, y: gameY, w: gameW, h: gameH },
    cam: { x: camX, y: camY, w: camW, h: camH, anchorX: effAnchor.x, anchorY: effAnchor.y, zoom: clampedZoom },
  };
}

const PRESET_GRID_ITEMS: Array<{
  id: Exclude<WebcamPreset, "auto" | "custom">;
  shortLabel: string;
  title: string;
}> = [
  { id: "top_left", shortLabel: "Top-Left", title: "Webcam in top-left corner" },
  { id: "top_right", shortLabel: "Top-Right", title: "Webcam in top-right corner" },
  { id: "middle_left", shortLabel: "Mid-Left", title: "Webcam on middle-left edge" },
  { id: "middle_right", shortLabel: "Mid-Right", title: "Webcam on middle-right edge" },
  { id: "bottom_left", shortLabel: "Bottom-Left", title: "Webcam in bottom-left corner" },
  { id: "bottom_center", shortLabel: "Bottom-Center", title: "Webcam at bottom-center" },
  { id: "bottom_right", shortLabel: "Bottom-Right", title: "Webcam in bottom-right corner" },
];

export interface GamingSplitControlsProps {
  webcamPreset: WebcamPreset;
  onWebcamPresetChange: (preset: WebcamPreset) => void;
  webcamX: number;
  onWebcamXChange: (x: number) => void;
  webcamY: number;
  onWebcamYChange: (y: number) => void;
  webcamZoom: number;
  onWebcamZoomChange: (zoom: number) => void;
  cropAnchorX: number;
  onCropAnchorXChange: (anchor: number) => void;
  cropPreview?: CropPreviewResponse | null;
  disabled?: boolean;
  compact?: boolean;
}

export function GamingSplitControls({
  webcamPreset,
  onWebcamPresetChange,
  webcamX,
  onWebcamXChange,
  webcamY,
  onWebcamYChange,
  webcamZoom,
  onWebcamZoomChange,
  cropAnchorX,
  onCropAnchorXChange,
  cropPreview,
  disabled = false,
  compact = false,
}: GamingSplitControlsProps) {
  const baseId = useId();
  const clientRects = computeClientGamingPreviewRects(
    webcamPreset,
    webcamX,
    webcamY,
    webcamZoom,
    cropAnchorX,
  );

  const gameRect = cropPreview?.game_w_ratio
    ? {
        x: cropPreview.game_x_ratio ?? clientRects.game.x,
        y: cropPreview.game_y_ratio ?? 0,
        w: cropPreview.game_w_ratio,
        h: cropPreview.game_h_ratio ?? 1,
      }
    : clientRects.game;

  const hasServerCamBox =
    cropPreview?.framing_mode === "gaming_split" &&
    typeof cropPreview.w_ratio === "number" &&
    typeof cropPreview.h_ratio === "number";

  const camRect = hasServerCamBox
    ? {
        x: cropPreview.x_ratio,
        y: cropPreview.y_ratio ?? 0,
        w: cropPreview.w_ratio,
        h: cropPreview.h_ratio ?? 0.33,
      }
    : clientRects.cam;

  const handleSelectNamedPreset = (preset: Exclude<WebcamPreset, "auto" | "custom">) => {
    const coords = WEBCAM_PRESET_ANCHORS[preset];
    onWebcamPresetChange(preset);
    onWebcamXChange(coords.x);
    onWebcamYChange(coords.y);
  };

  const handleFineTuneCustom = () => {
    if (hasServerCamBox && cropPreview) {
      if (typeof cropPreview.equivalent_x === "number") onWebcamXChange(cropPreview.equivalent_x);
      if (typeof cropPreview.equivalent_y === "number") onWebcamYChange(cropPreview.equivalent_y);
      if (typeof cropPreview.equivalent_zoom === "number") onWebcamZoomChange(cropPreview.equivalent_zoom);
    } else if (webcamPreset !== "auto" && webcamPreset !== "custom" && webcamPreset in WEBCAM_PRESET_ANCHORS) {
      const coords = WEBCAM_PRESET_ANCHORS[webcamPreset];
      onWebcamXChange(coords.x);
      onWebcamYChange(coords.y);
    }
    onWebcamPresetChange("custom");
  };

  const isManual = webcamPreset !== "auto";
  const detectedBadgeText = formatWebcamPresetLabel(
    cropPreview?.applied_webcam_preset || webcamPreset,
    cropPreview?.detected_zone,
  );

  return (
    <div className="rounded-xl border border-zinc-800 bg-[#0c0c0e] p-4 space-y-3.5 animate-fade-in">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <span className="text-[13px] font-semibold text-zinc-100">
            Gaming Split · Upper Game &amp; Lower Webcam
          </span>
          <p className="text-xs text-zinc-400 mt-0.5">
            {webcamPreset === "auto"
              ? "Automatically finds the player’s facecam anywhere on screen and places captions on the center seam."
              : webcamPreset === "custom"
              ? "Custom manual player webcam region (X, Y, and zoom) for the bottom half."
              : `Locked to ${formatWebcamPresetLabel(webcamPreset)} for the player half — adjust zoom or fine-tune X/Y below.`}
          </p>
        </div>
        <Badge variant="emerald" size="sm">{detectedBadgeText}</Badge>
      </div>

      {/* Mode Selection: Smart Auto-Detect vs Manual Corner Presets */}
      <div className="space-y-2">
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs font-medium text-zinc-200">Player webcam location</span>
          {webcamPreset === "auto" ? (
            <button
              type="button"
              disabled={disabled}
              onClick={handleFineTuneCustom}
              className="text-[11px] font-medium text-emerald-400 hover:text-emerald-300 transition-colors cursor-pointer disabled:opacity-50"
            >
              {hasServerCamBox ? "Fine-tune from detected box" : "Custom X / Y / Zoom"}
            </button>
          ) : (
            <button
              type="button"
              disabled={disabled}
              onClick={() => onWebcamPresetChange("auto")}
              className="text-[11px] font-medium text-emerald-400 hover:text-emerald-300 transition-colors cursor-pointer disabled:opacity-50"
            >
              Switch to Auto-Detect
            </button>
          )}
        </div>

        {/* Primary Auto-Detect Option */}
        <button
          type="button"
          role="radio"
          aria-checked={webcamPreset === "auto"}
          disabled={disabled}
          onClick={() => onWebcamPresetChange("auto")}
          className={`w-full flex items-center justify-between gap-3 rounded-xl border px-3 py-2.5 text-left transition-all focus-ring ${
            webcamPreset === "auto"
              ? "border-[#10b981] bg-[#10b981]/10 text-white ring-1 ring-[#10b981]/60"
              : "border-zinc-800 bg-[#121215] text-zinc-300 hover:border-zinc-700 hover:text-white"
          } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
        >
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <span className="text-xs font-semibold">Auto-Detect Facecam (Smart)</span>
              <Badge variant="emerald" size="sm">Recommended</Badge>
            </div>
            <p className="text-[11px] text-zinc-400 mt-0.5">
              Handles streamers with webcams in any corner, side edge, or scene layout change
            </p>
          </div>
          {webcamPreset === "auto" && (
            <span className="flex size-4 shrink-0 items-center justify-center rounded-full bg-[#10b981] text-zinc-950">
              <svg className="size-2.5 stroke-[3]" viewBox="0 0 24 24" fill="none" stroke="currentColor">
                <polyline points="20 6 9 17 4 12" />
              </svg>
            </span>
          )}
        </button>

        {/* Manual Corner & Edge Presets */}
        <div
          role="radiogroup"
          aria-label="Manual webcam position presets"
          className={`grid ${compact ? "grid-cols-2 sm:grid-cols-4" : "grid-cols-2 @sm:grid-cols-4"} gap-1.5 pt-0.5`}
        >
          {PRESET_GRID_ITEMS.map((item) => {
            const selected = webcamPreset === item.id;
            return (
              <button
                key={item.id}
                type="button"
                role="radio"
                aria-checked={selected}
                disabled={disabled}
                title={item.title}
                onClick={() => handleSelectNamedPreset(item.id)}
                className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors focus-ring ${
                  selected
                    ? "border-[#10b981] bg-[#10b981]/15 text-emerald-300 font-semibold"
                    : "border-zinc-800 bg-[#121215] text-zinc-400 hover:border-zinc-700 hover:text-zinc-200"
                } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
              >
                {item.shortLabel}
              </button>
            );
          })}
          <button
            type="button"
            role="radio"
            aria-checked={webcamPreset === "custom"}
            disabled={disabled}
            title="Custom X, Y, and zoom region"
            onClick={handleFineTuneCustom}
            className={`rounded-lg border px-2.5 py-1.5 text-xs font-medium transition-colors focus-ring ${
              webcamPreset === "custom"
                ? "border-[#10b981] bg-[#10b981]/15 text-emerald-300 font-semibold"
                : "border-zinc-800 bg-[#121215] text-zinc-400 hover:border-zinc-700 hover:text-zinc-200"
            } ${disabled ? "opacity-50 cursor-not-allowed" : "cursor-pointer"}`}
          >
            Custom X/Y
          </button>
        </div>
      </div>

      {/* 16:9 Source Dual-Region Map (Gameplay + Webcam) */}
      <div className="flex flex-col sm:flex-row items-center gap-3 rounded-xl border border-zinc-800/90 bg-[#111114] p-3">
        <div
          className="relative aspect-video w-full max-w-[180px] shrink-0 rounded-lg border border-zinc-700 bg-[#070709] overflow-hidden shadow-inner"
          aria-label="16:9 source capture map"
        >
          {/* Upper half Gameplay crop indicator */}
          <div
            className="absolute border border-emerald-400/75 bg-emerald-500/12 rounded-[2px] flex items-start justify-center pt-1 transition-all duration-150"
            style={{
              left: `${Math.round(gameRect.x * 100)}%`,
              top: `${Math.round(gameRect.y * 100)}%`,
              width: `${Math.round(gameRect.w * 100)}%`,
              height: `${Math.round(gameRect.h * 100)}%`,
            }}
          >
            <span className="px-1 py-0.2 rounded bg-black/75 text-[8px] font-mono font-semibold text-emerald-300">
              TOP: GAME
            </span>
          </div>

          {/* Lower half Webcam crop indicator */}
          {webcamPreset === "auto" && !hasServerCamBox ? (
            <div className="absolute inset-1.5 border border-dashed border-amber-400/55 rounded pointer-events-none flex items-end justify-start p-1">
              <span className="px-1.5 py-0.5 rounded bg-black/80 border border-amber-400/40 text-[8px] font-mono font-semibold text-amber-300">
                AUTO SCAN CAM
              </span>
            </div>
          ) : (
            <div
              className="absolute border-2 border-amber-400 bg-amber-400/20 rounded-[3px] flex items-center justify-center shadow-sm transition-all duration-150"
              style={{
                left: `${Math.round(camRect.x * 100)}%`,
                top: `${Math.round(camRect.y * 100)}%`,
                width: `${Math.max(12, Math.round(camRect.w * 100))}%`,
                height: `${Math.max(16, Math.round(camRect.h * 100))}%`,
              }}
            >
              <span className="px-1 rounded bg-black/85 text-[8px] font-mono font-bold text-amber-300">
                CAM
              </span>
            </div>
          )}
        </div>

        <div className="flex-1 w-full space-y-2">
          {/* Upper Gameplay Horizontal Anchor */}
          <div className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <label htmlFor={`${baseId}-game-anchor`} className="font-medium text-zinc-200">
                Upper game horizontal anchor
              </label>
              <span className="font-mono text-emerald-400">{Math.round(cropAnchorX * 100)}%</span>
            </div>
            <div className="flex items-center gap-2">
              <input
                id={`${baseId}-game-anchor`}
                type="range"
                min={0}
                max={100}
                step={5}
                disabled={disabled}
                value={Math.round(cropAnchorX * 100)}
                onChange={(e) => onCropAnchorXChange(Number(e.target.value) / 100)}
                className="w-full accent-[#10b981] cursor-pointer disabled:opacity-50"
              />
              <button
                type="button"
                disabled={disabled}
                onClick={() => onCropAnchorXChange(0.5)}
                className="px-2 py-0.5 rounded border border-zinc-700 bg-zinc-900 text-[11px] font-medium text-zinc-300 hover:text-white cursor-pointer shrink-0"
                title="Center gameplay on crosshair (50%)"
              >
                Center
              </button>
            </div>
          </div>

          {cropPreview?.fallback_reason && (
            <p className="text-[11px] text-amber-300/95 leading-snug">
              {cropPreview.fallback_reason}
            </p>
          )}
        </div>
      </div>

      {/* Manual Webcam Zoom & Position Fine-Tuning */}
      {isManual && (
        <div className="pt-2.5 border-t border-zinc-800 space-y-3">
          {/* Webcam Zoom */}
          <div className="space-y-1">
            <div className="flex items-center justify-between text-xs">
              <label htmlFor={`${baseId}-cam-zoom`} className="font-medium text-zinc-200">
                Webcam crop zoom
              </label>
              <span className="font-mono text-amber-300">{webcamZoom.toFixed(1)}×</span>
            </div>
            <div className="flex items-center gap-2">
              <span className="text-[10px] text-zinc-500 shrink-0">Wide</span>
              <input
                id={`${baseId}-cam-zoom`}
                type="range"
                min={12}
                max={50}
                step={1}
                disabled={disabled}
                value={Math.round(webcamZoom * 10)}
                onChange={(e) => onWebcamZoomChange(Number(e.target.value) / 10)}
                className="w-full accent-[#10b981] cursor-pointer disabled:opacity-50"
              />
              <span className="text-[10px] text-zinc-500 shrink-0">Tight</span>
            </div>
          </div>

          {/* Webcam X & Y Sliders */}
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
            <div className="space-y-1">
              <div className="flex items-center justify-between text-xs">
                <label htmlFor={`${baseId}-cam-x`} className="font-medium text-zinc-300">
                  Webcam horizontal (X)
                </label>
                <span className="font-mono text-zinc-200">{Math.round(clientRects.cam.anchorX * 100)}%</span>
              </div>
              <input
                id={`${baseId}-cam-x`}
                type="range"
                min={0}
                max={100}
                step={2}
                disabled={disabled}
                value={Math.round(clientRects.cam.anchorX * 100)}
                onChange={(e) => {
                  const nextX = Number(e.target.value) / 100;
                  if (webcamPreset !== "custom") {
                    onWebcamYChange(clientRects.cam.anchorY);
                    onWebcamPresetChange("custom");
                  }
                  onWebcamXChange(nextX);
                }}
                className="w-full accent-[#10b981] cursor-pointer disabled:opacity-50"
              />
            </div>

            <div className="space-y-1">
              <div className="flex items-center justify-between text-xs">
                <label htmlFor={`${baseId}-cam-y`} className="font-medium text-zinc-300">
                  Webcam vertical (Y)
                </label>
                <span className="font-mono text-zinc-200">{Math.round(clientRects.cam.anchorY * 100)}%</span>
              </div>
              <input
                id={`${baseId}-cam-y`}
                type="range"
                min={0}
                max={100}
                step={2}
                disabled={disabled}
                value={Math.round(clientRects.cam.anchorY * 100)}
                onChange={(e) => {
                  const nextY = Number(e.target.value) / 100;
                  if (webcamPreset !== "custom") {
                    onWebcamXChange(clientRects.cam.anchorX);
                    onWebcamPresetChange("custom");
                  }
                  onWebcamYChange(nextY);
                }}
                className="w-full accent-[#10b981] cursor-pointer disabled:opacity-50"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
