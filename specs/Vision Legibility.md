# Vision Legibility Module
The module uses these fixed assumptions:

Parameter|Value
---|---
Viewing distance|0.9572 m
Visual acuity|20/20
Minimum angular resolution|1 arcminute
Approximate perceptual sampling resolution|91.2 pixels/inch
Output dimension units|Inches
Legibility score range|0–100

The viewing distance is the arithmetic mean of three feet (0.9144 metres) and one metre.

The module uses a hybrid approach combining image degradation with vision-model analysis, rather than relying exclusively on edge detection. 
This allows the evaluation to give greater weight to scientifically significant information.

The module separates analysis of the original image from analysis of the degraded image, so the second model call cannot use the reference to reconstruct unreadable details. 
I’m checking raster sizing, score calculation, and error handling with a mocked API client

The module uses `OPENAI_API_KEY` for authentication. Image calls use
`OPENAI_VISION_MODEL` (default `gpt-4.1`), while the text-only comparison uses
`OPENAI_TEXT_MODEL` (default `gpt-6-luna`). The `vision_model` argument to
`evaluate_legibility()` or `model` argument to `estimate_legibility()` overrides
the image model only.

# Basic functionality

```
from visionlegibility import estimate_legibility

score = estimate_legibility(
    image="figure.png",
    width_inches=6.0,
    height_inches=4.0
)

print(f"Legibility: {score:.2f}%")
```

The `image` argument accepts a file path, raw image bytes, or a Pillow image object.

## Evaluation methodology
The module performs three independent model calls.
    
1. Identify significant features • Assign importance weights
2. Simulate human vision • Resampling and contrast attenuation
   - Independently identify recognizable features
3. Compare feature inventories • Text-only model evaluation

**Yields: Weighted legibility score (0–100)**

## Feature importance
The model assigns each identified feature an importance weight:
|Weight|Significance|
|:-:|---|
3|Essential to interpretation
2|Supporting information
1|Incidental but meaningful

## Feature recognition
Each feature is subsequently evaluated according to how well it survives the perceptual simulation.
|Rating|Recognition|
|:-:|---|
|0|Unrecognizable|
|1|Fragmentary|
|2|Partially recognizable|
|3|Mostly recognizable|
|4|Fully recognizable|

The final score is calculated programmatically rather than by the vision model:
$$
L=100\frac{\sum_{i=1}^{n}w_i r_i}{4\sum_{i=1}^{n}w_i}
$$

Where $w_i$ is the importance weight and $r_i$ is the recognition rating of feature $i$.
    
## Interpreting the score
I would initially use the following thresholds for your scientific poster layout optimizer, subject to empirical calibration.

|Score|Interpretation|
|:-:|-|
|90–100|Excellent • Nearly all meaningful details recognizable.|
|80–89|Good • Minor loss of visual information.|
|65–79|Marginal • Some significant details compromised.|
|40–64|Poor • Substantial information loss.|
|0–39|Unacceptable • Most meaningful information lost.|

# Additional functionality
The module provides two additional public functions.

`simulate_view()` generates the perceptually degraded image without making any API calls.
```
from visionlegibility import simulate_view

image = simulate_view("figure.png", 6.0, 4.0)
image.save("simulated.png")
```

`evaluate_legibility()` returns a detailed assessment, including individual feature ratings and explanations.

```
from visionlegibility import evaluate_legibility
result = evaluate_legibility("figure.png", 6.0, 4.0)
print(result.score)
print(result.simulated_size_pixels)
for feature in result.features:
    print(
        feature.description,
        feature.importance,
        feature.recognition,
        feature.explanation
    )
```

# Limitations and validation
The module's perceptual simulation is based on the conventional one-arcminute resolution threshold for 20/20 visual acuity. NCBI+1
 It assumes normal lighting, frontal viewing and a white background.

## There are several qualifications:
- The score estimates information retention rather than the probability of human comprehension.
- The Gaussian filtering approximates, but does not fully model, human contrast sensitivity.
- Vision models may resize submitted images internally, affecting their recognition performance. 
  OpenAI API
- Each evaluation requires three API calls.
- The simulation, scoring algorithm, input validation and mocked API integration passed local tests. 
Live API execution and calibration against human observers have not been performed.
For your poster layout optimizer, I would calculate and cache the minimum acceptable physical dimensions of each image rather than invoke this function every time its container is resized.

# Sample Implementation

Below is an explicit implementation of the three sequential API calls from image_legibility.py, without hiding the calls behind a common wrapper function.

It uses the OpenAI Responses API with Structured Outputs to ensure that the returned JSON conforms to predefined schemas. 
OpenAI API Reference+1

# Processing sequence

## API Call 1
**(Original Image)**
Identify features and assign importance weights.

## API Call 2
**(Simulated Image)**
Independently identify discernible features.

## API Call 3
Compare the two JSON responses. No images submitted.

# Calculate weighted legibility score in Python

## 1. Initialization and image preparation
This example reuses the perceptual simulation function, prompts and JSON schemas from the previously supplied module.

```python
import json
import os
from openai import OpenAI

from image_legibility import (
    simulate_view,
    _load_image,
    _data_url,
    _REFERENCE_PROMPT,
    _REFERENCE_SCHEMA,
    _OBSERVATION_PROMPT,
    _OBSERVATION_SCHEMA,
    _COMPARISON_PROMPT,
    _COMPARISON_SCHEMA,
)

client = OpenAI()
model = os.environ.get("OPENAI_VISION_MODEL") or "gpt-4.1"
text_model = os.environ.get("OPENAI_TEXT_MODEL") or "gpt-6-luna"

image_path = "figure.png"

width_inches = 6.0
height_inches = 4.0

original_image = _load_image(image_path)

simulated_image = simulate_view(
    original_image,
    width_inches,
    height_inches
)

original_url = _data_url(original_image)
simulated_url = _data_url(simulated_image)
```

## 2. API Call 1 — Reference feature inventory
Submit the original image and ask the model to identify meaningful visual features and assign importance weights.

```python
reference_response = client.responses.create(
    model=model,
    store=False,
    input=[
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": _REFERENCE_PROMPT
                },
                {
                    "type": "input_image",
                    "image_url": original_url,
                    "detail": "high"
                }
            ]
        }
    ],
    text={
        "format": {
            "type": "json_schema",
            "name": "reference_features",
            "strict": True,
            "schema": _REFERENCE_SCHEMA
        }
    }
)

reference = json.loads(reference_response.output_text)

# Assign a unique identifier to each feature.
for index, feature in enumerate(reference["features"]):
    feature["feature_id"] = index
```

### Example Result

```json
{
    "features": [
        {
            "feature_id": 0,
            "description": "Horizontal axis labeled Time (seconds)",
            "importance": 3
        },
        {
            "feature_id": 1,
            "description": "Vertical axis labeled Temperature (°C)",
            "importance": 3
        },
        {
            "feature_id": 2,
            "description": "Red curve increases from 20 to 80",
            "importance": 3
        },
        {
            "feature_id": 3,
            "description": "Legend identifies red as Treatment A",
            "importance": 2
        },
        {
            "feature_id": 4,
            "description": "Dashed horizontal gridlines",
            "importance": 1
        }
    ]
}
```

## 3. API call 2 — Blind evaluation
Submit only the simulated image. 
The model is not given the reference inventory or the original image.
It is important that this call not include previous_response_id or any other mechanism that carries forward the context of the first call.

```python
observation_response = client.responses.create(
    model=model,
    store=False,
    input=[
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": _OBSERVATION_PROMPT
                },
                {
                    "type": "input_image",
                    "image_url": simulated_url,
                    "detail": "high"
                }
            ]
        }
    ],
    text={
        "format": {
            "type": "json_schema",
            "name": "blind_observations",
            "strict": True,
            "schema": _OBSERVATION_SCHEMA
        }
    }
)
observations = json.loads(
    observation_response.output_text
)
```

### Example Result

```json
{
    "observations": [
        "Horizontal axis reads Time (seconds).",
        "Vertical axis appears to read Temperature; units are unreadable.",
        "Red curve rises from approximately 20 to 80.",
        "A red legend marker is visible, but its text is unreadable.",
        "Dashed horizontal gridlines are visible."
    ]
}
```

## 4. API call 3 — Feature comparison
Submit the two JSON objects to the model. No image processing is required for this call.

```python
comparison_input = {
    "reference": reference["features"],
    "observations": observations["observations"]
}

comparison_response = client.responses.create(
    model=text_model,
    store=False,
    input=[
        {
            "role": "user",
            "content": [
                {
                    "type": "input_text",
                    "text": _COMPARISON_PROMPT
                },
                {
                    "type": "input_text",
                    "text": json.dumps(
                        comparison_input,
                        ensure_ascii=False
                    )
                }
            ]
        }
    ],
    text={
        "format": {
            "type": "json_schema",
            "name": "feature_comparison",
            "strict": True,
            "schema": _COMPARISON_SCHEMA
        }
    }
)

comparison = json.loads(
    comparison_response.output_text
)
```

### Example Result

```json
{
    "ratings": [
        {
            "feature_id": 0,
            "recognition": 4,
            "explanation": "Axis label fully recognized."
        },
        {
            "feature_id": 1,
            "recognition": 3,
            "explanation": "Label recognized but units unreadable."
        },
        {
            "feature_id": 2,
            "recognition": 4,
            "explanation": "Curve and approximate values recognized."
        },
        {
            "feature_id": 3,
            "recognition": 1,
            "explanation": "Marker visible but text unreadable."
        },
        {
            "feature_id": 4,
            "recognition": 4,
            "explanation": "Gridlines fully recognized."
        }
    ]
}
```

## 5. Calculate the legibility score
The score is calculated deterministically in Python, not by the model.

```python
features = {
    feature["feature_id"]: feature
    for feature in reference["features"]
}

ratings = {
    rating["feature_id"]: rating["recognition"]
    for rating in comparison["ratings"]
}

if (
    not features
    or features.keys() != ratings.keys()
    or len(ratings) != len(comparison["ratings"])
):
    raise ValueError("Invalid feature inventory or ratings")

weighted_sum = sum(
    feature["importance"] * ratings[feature_id]
    for feature_id, feature in features.items()
)

maximum_score = 4 * sum(
    feature["importance"]
    for feature in features.values()
)

legibility_score = 100.0 * weighted_sum / maximum_score

print(f"Legibility: {legibility_score:.2f}%")
```

For the hypothetical responses above:
Estimated legibility
# 81.25%

Attribute|Importance|Recognition
-|:-:|:-:
Horizontal axis label|3|4/4
Vertical axis label|3|3/4
Data curve|3|4/4
Legend|2|1/4
Gridlines|1|4/4

## 6. Optimizing for repeated evaluations
For your poster layout optimizer, there are two useful optimizations:
- Parallel execution: The first and second API calls are independent and can execute concurrently using AsyncOpenAI and `asyncio.gather()`. 
The third call depends on both responses.
- Reference caching: The first API call needs to execute only once per original image. 
Its result can be cached and reused for every subsequent evaluation at different physical dimensions.
Consequently, evaluating the same image at ten different sizes would require only 21 API calls instead of 30.

The example uses the configured text model for the third call.
The example JSON responses are illustrative; I have not executed these requests against the live API.