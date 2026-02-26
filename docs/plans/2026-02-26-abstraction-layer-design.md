# Abstraction Layer Design: Implicit Knowledge Extraction

## Problem

The Visulize pipeline produces tool-specific knowledge (e.g., Blender node names, modifier settings). An agent targeting Unity, Unreal, or custom HLSL cannot use this output directly. The extracted skill from an "Anime Grass in Blender" tutorial is useless to an agent writing URP shaders.

## Solution

Add an `abstract_knowledge` task at the end of the cascade that transforms tool-specific (explicit) knowledge into engine-agnostic (implicit) knowledge. Both layers carry inline source references so agents can trace any claim back to raw evidence.

## Knowledge Layers

| Layer | Name | Contains | Example |
|-------|------|----------|---------|
| Explicit | Tool-specific skill | Node names, modifier settings, menu paths | "Distribute Points on Faces → Instance on Points" |
| Implicit | Abstract knowledge | Rendering concepts, algorithms, parameters | "Density-masked instance scattering with vertex color filter" |

Both layers are first-class outputs. Neither replaces the other.

## Pipeline Position

```
analyze_frames + summarize_transcript
    → annotate_section
    → compile_summary
    → extract_skill          (explicit knowledge)
    → abstract_knowledge     (implicit knowledge)   ← NEW
```

`abstract_knowledge` depends on `extract_skill`. It receives the explicit skill result, all section annotations, keyframe paths, and video metadata.

## Reference Notation System

Every knowledge statement carries inline references using compact notation:

```
[S{section}:F{frame}]     — keyframe reference
[S{section}:T{mm:ss}]     — transcript timestamp
[S{section}]              — entire section
```

Examples:
- `[S1:F0]` → `sections/001/keyframes/frame_000.png`
- `[S4:T12:41]` → transcript at 12m41s in section 4
- `[S6]` → all data for section 6

References resolve via the job manifest. An agent can always "zoom in" from any knowledge claim to raw visual/audio evidence.

## Output Schema: `abstract_knowledge`

### 1. Techniques Array

Each rendering technique extracted from the video:

```yaml
technique:
  id: "density-masked-scattering"
  name: "Density-Masked Instance Scattering"

  concept:
    description: >
      Distribute object instances across a surface, filtered by a
      painted grayscale mask [S1:F1]. Black regions produce zero-scale
      (invisible) instances [S1:T6:42].
    category: "instancing / object scattering"
    related_concepts:
      - "GPU instancing"
      - "terrain splatmap"
      - "density map"

  algorithm:
    description: >
      1. Generate candidate points on surface faces (Poisson/random) [S1:F2]
      2. At each point, sample mask value from vertex color [S1:T5:30]
      3. instance_scale = base_scale * random(0.7, 1.3) * mask_value [S1:T6:42]
      4. instance_rotation = random(0, pi) on vertical axis [S1:T5:55]
      5. Optionally apply smooth step to mask for transition control [S1:T7:10]
    math:
      - "scale = base_scale * rand(0.7, 1.3) * mask_sample"
      - "rotation = rand(0, pi) around up_vector"

  parameters:
    model_complexity: "16 triangles [S1:F0, S1:T2:20]"
    rotation_range: "0-pi radians, vertical axis only [S1:T5:55]"
    mask_interpolation: "continuous 0-1, optional ramp [S1:T7:10]"

  evidence:
    keyframes:
      - "sections/001/keyframes/frame_001.png"
      - "sections/001/keyframes/frame_002.png"
    transcript_ranges:
      - section: 1
        start: "2:20"
        end: "7:10"
    explicit_mapping:
      tool: "Blender"
      implementation: >
        Distribute Points on Faces → Instance on Points →
        Named Attribute mask → Math Multiply → Join Geometry →
        Realize Instance
```

### 2. Visual Target

The aesthetic goal described in engine-agnostic terms:

```yaml
visual_target:
  style: "Anime/cel-shaded grass field"
  key_properties:
    - "Two-tone color with noise-based variation [S3:F0]"
    - "Hard shadow boundary responding to light direction [S4:F0]"
    - "Synchronized wind: slow wave + fast noise [S5:F0]"
    - "Smooth grass-to-terrain transition via shared mask [S3:F2]"
  reference_frames:
    - path: "sections/004/keyframes/frame_002.png"
      description: "Final beauty render - target aesthetic"
    - path: "sections/003/keyframes/frame_000.png"
      description: "Color vs value pass separation"
  color_palette:
    grass_highlight: "bright yellow-green [S4:F0]"
    grass_shadow: "deeper teal-green [S4:F0]"
    dirt: "warm beige/brown [S4:F2]"
```

### 3. Technique Relationships

How techniques compose into the complete effect:

```yaml
composition:
  - "Scattering [1] places instances filtered by mask [2]"
  - "Normal transfer [3] feeds into cel shader [4,5]"
  - "Wind [6] drives both rotation and color darkening via data passing [7]"
  - "LOD [8] optimizes the scattering [1] at distance"
```

## Changes to `extract_skill` (Explicit Knowledge)

The existing `extract_skill` output gains evidence links. Each step gets `evidence` with the same reference notation:

```yaml
step:
  title: "Generate Grass via Geometry Nodes"
  actions:
    - "Distribute Points on Faces → Instance on Points [S1:F2]"
    - "Named Attribute 'Grass' reads vertex color mask [S1:T5:30]"
  evidence:
    keyframes: ["sections/001/keyframes/frame_002.png"]
    sections: [1]
```

## Implementation Changes

### models.py
- Add `TaskType.ABSTRACT_KNOWLEDGE = "abstract_knowledge"`

### scheduler.py
- Add `_try_spawn_abstract()` method
- Called after `extract_skill` completes
- Context includes: extract_skill result, all section annotations, keyframe paths, video meta

### Tests
- Unit test: scheduler spawns abstract_knowledge after extract_skill
- Unit test: abstract_knowledge context includes all required data
- Update integration test to cover the new cascade step

## Expected Techniques per Tutorial Type

| Video Type | Likely Techniques |
|---|---|
| Grass tutorial (Blender) | Instance scattering, vertex mask, normal transfer, cel shading, procedural wind |
| Water shader (Unity) | FFT waves, fresnel, caustics, foam mask, depth fade |
| Lighting tutorial | HDRI setup, bounce light, ambient occlusion, color grading |
| Character shader | Subsurface scattering, rim light, outline, eye shader |

The abstraction layer makes all of these transferable across engines.
