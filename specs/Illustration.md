# OpenAI GPT-Image-2.6 Module Outline
OpenAI's GPT-Image-2.6 is a general-purpose image generation and editing model capable of producing everything from photorealistic photographs to scientific illustrations, technical diagrams, infographics, vector graphics and animations.

It is available in two variants:
- **GPT-Image-2.6 Sunburst** (gpt-image-2.6-sunburst) — optimized for detailed illustrations, complex compositions and precise editing.
- **GPT-Image-2.6 Flare** (gpt-image-2.6-flare) — optimized for faster generation and iterative design.
Both accept text and reference images as input. OpenAI API+2

# Types of images it can generate
Image category | Examples
-|-
Photorealistic | People, landscapes, environments, objects
Scientific illustrations | Cellular structures, anatomical illustrations, biological mechanisms
Technical diagrams | System architectures, engineering schematics, cutaway illustrations
Flowcharts | Research workflows, experimental protocols, decision trees
Conceptual diagrams | Relationships, theoretical models, causal mechanisms
Infographics | Visually organized information, statistical summaries
Charts and plots | Scatterplots, bar charts, line graphs, heatmaps
Vector illustrations | Icons, symbols, scalable illustrations
Artistic illustrations | Watercolors, paintings, line drawings, cartoons
3D-style renderings | Molecular structures, equipment, physical models
Educational graphics | Annotated illustrations, explanatory diagrams
Graphic design | Posters, logos, typography, presentation graphics
Animations | Animated GIFs, sequential processes

## Supported output formats
One particularly significant feature of GPT-Image-2.6 is its support for actual vector graphics (SVG), in addition to raster images.

Format | Characteristics
-|-
PNG | Lossless raster, optional transparency
JPEG | Compressed raster
WebP | Compressed raster, optional transparency
SVG | Editable, scalable vector graphics
GIF | Animation supporting 2–16 frames

SVG output contains actual vector paths, shapes and colors rather than an embedded bitmap. Internally, the API generates a reference image and then produces the corresponding SVG. SVG generation requires appropriate API project access. OpenAI API+1

## Generation and editing capabilities
Capability | Description
-|-
Text-to-image | Generate an original image from a textual description
Image-to-image | Generate a new image based on an existing image
Style transfer | Adopt the visual character of a reference image without reproducing its subject
Image composition | Combine elements from multiple reference images
Selective editing | Modify specific objects or regions
Markup-guided editing | Indicate regions to modify using visual annotations
Background removal | Isolate objects against transparency
Text rendering | Incorporate labels, annotations and headings
Text translation | Replace text while attempting to preserve the surrounding design
Sketch conversion | Convert rough drawings into polished illustrations

## Image generation parameters
Parameter	| Supported values
-|- 
Maximum pixel count	| 8,294,400 (4K)
Maximum edge dimension	| 3,840 pixels
Aspect ratio	| 1:3 through 3:1
Custom dimensions	| Multiples of 16 pixels
Rendering quality	| low, medium, high, xhigh, max, auto
Reasoning complexity	| low, medium, high
Background	| Transparent, opaque, automatic

Reasoning complexity and rendering quality are independent parameters. Complexity governs how extensively the model plans the image; quality governs the level of rendered detail. OpenAI API+1

`generate_illustration` accepts `quality` (default `high`) and output dimensions in pixels. The output density defaults to 150 DPI from `PRINTED_IMAGE_DENSITY`; callers convert screen CSS pixels to print pixels before generation. For image generation, dimensions are rounded up to multiples of 16. Sizes outside the 655,360–8,294,400 pixel range or the 3,840-pixel edge limit are scaled proportionally before rounding. For aspect ratios outside 1:3–3:1, the short edge is extended to the nearest supported ratio and rounded up to the nearest multiple of 16 pixels for the API request. The returned SVG is cropped to the centered original-aspect area, removing the added background while retaining the generated illustration without distortion. The cropped SVG dimensions need not be multiples of 16. Chart rendering converts print pixels to physical inches using the output density.

# Suitability for scientific posters
Distinguish between images that require visual plausibility and those that require scientific or mathematical precision.
| Scientific graphic | Recommended generation method |
|-------------------|-------------------------------|
| Conceptual illustration | GPT-Image-2.6 |
| Graphical abstract | GPT-Image-2.6 |
| Biological mechanism | GPT-Image-2.6 with scientific validation |
| Experimental apparatus | GPT-Image-2.6 with reference images |
| Research workflow | GPT-Image-2.6 SVG or Graphviz |
| Anatomical illustration | GPT-Image-2.6 with scientific validation |
| Statistical plot | Matplotlib, Plotly or equivalent |
| Quantitative chart | Programmatically generated SVG |
| Molecular structure | RDKit or specialized molecular software |
| Mathematical equation | LaTeX |

An image generation model can produce a convincing statistical plot without faithfully representing the underlying data. Similarly, it can introduce errors into scientific illustrations, annotations and diagrams.

For scientific poster illustrations, I would initially test Sunburst using these API parameters:
model="gpt-image-2.6-sunburst"quality="high"complexity="high"output_format="svg"
For photorealistic or richly textured illustrations, I would use PNG instead.

**SVG support is particularly valuable for this application**, since it allows illustrations to be resized without pixelation as poster containers change dimensions. It also makes programmatic modifications to colors, strokes and other graphical attributes possible, although it does not guarantee that every graphical element will be logically structured or semantically identifiable.

# Official documentation
- Image generation API guide
- GPT-Image-2.6 prompting guide with illustrated examples
- Sunburst model specifications
- Flare model specifications

# Functionality

The source text establishes the scientific context, terminology, methodology, data and qualifications. The section-specific text establishes what the graphic should communicate.

Implement as a two-stage process, with an intermediate decision about the most appropriate type of graphic rather than automatically generating an illustration.

# Proposed architecture
## Inputs
  - Poster source text (complete scientific context)
  - Section-specific text (communication objective)

### Stage 1 — Text reasoning model
Identify findings, extract data, select graphic type and generate a specification. ➔ Yields:
- Image prompt (Qualitative or conceptual content)
- Chart specification (Quantitative content)

### Stage 2A
Image prompt (Qualitative or conceptual content) ➔ GPT-Image (Illustration or diagram)

## Stage 2B
Chart specification ➔ Matplotlib (Accurate quantitative chart)

## Stage 3
Graphic validation  ➔ Poster section graphic

***The first model should also be permitted to conclude that no graphic is warranted.***

# Automatic selection of graphic type
The reasoning model should determine which form of visual communication best represents the section's content.
Section content|Preferred graphic
---|---
Comparison between experimental groups|Bar chart or dot plot
Change over time|Line chart
Relationship between variables|Scatterplot
Distribution of measurements|Histogram or box plot
Multivariate relationships|Heatmap
Experimental procedure|Flowchart
Biological mechanism|Scientific illustration
Structural relationships|Schematic diagram
Qualitative findings|Conceptual illustration
Proposed explanatory mechanism|Conceptual model
Complex experimental apparatus|Technical illustration
Geographical distribution|Map
Insufficient visually representable information|No graphic

The section heading alone should not determine the graphic type. A Results section might warrant a conceptual diagram rather than a quantitative chart, for example.

# Prompt-generation prompt
Use the following reusable prompt with a text-capable reasoning model. 
It accommodates source text several kilobytes in length, including Markdown, tables and equations.

```text
Scientific Poster Graphic Specification Generator
Role
You are an expert in scientific visualization, scientific illustration, data visualization and visual communication.

Your task is to determine the most effective graphic for a specific section of a scientific research poster and generate a specification for producing that graphic.
Inputs
Complete source text
<source_text>
{source_text}
</source_text>
Section name
<section_name>
{section_name}
</section_name>
Derived section-specific text
<section_text>
{section_text}
</section_text>
Objectives
The graphic should:
- Communicate the most important scientific information presented in the section.
- Complement rather than simply repeat the section text.
- Be scientifically accurate and consistent with the source material.
- Engage the attention of a viewer at a distance of approximately one meter.
- Be immediately understandable without extensive examination.
- Minimize unnecessary visual complexity.
- Be suitable for inclusion in a professional scientific research poster.
- Remain legible when resized within reasonable limits.
Analysis
1. Analyze the complete source text to establish the scientific context.
2. Identify the principal findings, concepts, processes and relationships communicated by the section-specific text.
3. Determine which information would benefit most from visual representation.
4. Retrieve any supporting information or quantitative data from the source text.
5. Identify the most appropriate graphic type.
6. Determine whether sufficient information exists to generate a scientifically accurate graphic.
7. Produce a self-contained graphic-generation specification.
Scientific integrity
- Treat the source text as the authoritative source of scientific information.
- Treat the section-specific text as the primary communication objective.
- Do not introduce unsupported findings, measurements, relationships or conclusions.
- Do not invent missing quantitative data.
- Preserve units, measurement scales, uncertainty and statistical qualifications.
- Do not infer causation from correlation.
- Clearly distinguish observed results from proposed or hypothetical mechanisms.
- If the section-specific text contradicts the source text, report the discrepancy.
- Do not generate synthetic images that could be mistaken for actual experimental observations, micrographs or clinical evidence.
- If insufficient information exists to produce a meaningful graphic, return a recommendation of "none."
Graphic selection
Select the most appropriate graphic type from:
- scientific_illustration
- conceptual_illustration
- technical_illustration
- schematic
- flowchart
- conceptual_model
- bar_chart
- line_chart
- scatter_plot
- dot_plot
- histogram
- box_plot
- heatmap
- map
- infographic
- other
- none
Graphic design requirements
- Prefer a single dominant visual message.
- Use clear visual hierarchy.
- Minimize the number of visual elements.
- Use short, scientifically accurate labels.
- Avoid decorative elements that do not contribute to comprehension.
- Maintain strong foreground/background contrast.
- Use an accessible color palette.
- Avoid unnecessary borders, titles and captions.
- Recommend an aspect ratio appropriate to the content.
Output requirements
For illustrations and conceptual graphics, generate a detailed, self-contained image-generation prompt describing:
- Subject matter
- Scientific context
- Required visual elements
- Relationships between elements
- Composition
- Visual style
- Color treatment
- Required labels
- Scientific constraints
- Prohibited visual elements
For quantitative graphics, generate a structured chart specification containing the source-supported data, variables, units, axis labels, series, uncertainty and rendering requirements.

Return a structured JSON object. Do not generate the graphic itself.
```

# Structured response
Have the reasoning model return an object with the following structure:
```json
{
  "recommended": true,
  "graphic_type": "scientific_illustration",
  "rendering_method": "image_generation",
  "communication_objective": "",
  "scientific_context": "",
  "key_message": "",
  "rationale": "",
  "source_evidence": [],
  "required_elements": [],
  "required_labels": [],
  "prohibited_elements": [],
  "scientific_qualifications": [],
  "data_sufficiency": "sufficient",
  "aspect_ratio": 1.5,
  "estimated_complexity": "low",
  "image_generation_prompt": "",
  "chart_specification": null,
  "caption": "",
  "warnings": []
}
```

The image_generation_prompt is passed directly to the image-generation model, whereas chart_specification is passed to the deterministic Matplotlib renderer. A chart specification contains `chart_type`, optional `title`, `x_label` and `y_label`, and data in one of these forms:
- Bar charts: `categories` and `series`, each with a `label`, `values` and optional `uncertainty`.
- Line charts and dot plots: `x_values` and `series`, each with a `label`, `values` and optional `uncertainty`.
- Scatter plots: `series`, each with a `label`, `x_values`, `y_values` and optional `x_uncertainty` and `y_uncertainty`.
- Histograms and box plots: `series`, each with a `label` and raw `values`; histograms may also set `bins`.
- Heatmaps: `x_labels`, `y_labels` and a rectangular `values` matrix; an optional `colorbar_label` describes the values.

All numeric data and uncertainty values must come from the source text. Series arrays must match their corresponding category or coordinate arrays.

The original source text does not ordinarily need to be passed to the image-generation model, because the generated prompt already contains the relevant scientific information.

# Example: Results section
Suppose a hypothetical Results section contains the following text:
> - Treatment with compound X reduced cellular proliferation by 42% compared with the untreated control group. 
> - Cell viability remained largely unchanged.

Assume the complete source text also contains these measurements:

Group	Relative proliferation|Cell viability
-+-
Control	100%|98%
Treatment	58%|96%

The reasoning model could determine that a quantitative comparison is the most effective visual representation.

Alternatively, if the source text described cellular proliferation qualitatively without adequate numerical data, the reasoning model might generate the following image prompt:
> Create a clean, publication-quality scientific schematic comparing untreated cells with cells exposed to compound X.

> Use two adjacent panels of equal size. 
> The left panel represents the untreated control group and depicts actively proliferating cells. 
> The right panel represents the treatment group and depicts reduced proliferative activity while retaining viable cells.

> Use simplified cellular forms, restrained scientific colors, consistent line weights and a white background.

> Label the panels "Control" and "Compound X."

The illustration is conceptual and must not resemble an actual microscopy image. Do not depict cell death, specific molecular pathways, numerical measurements or mechanisms of action unless explicitly supported by the source material.

Make the illustration understandable at a viewing distance of one meter, using minimal text and a landscape composition.

# Incorporating a style reference
If you also supply an image establishing the desired graphical character, I would keep scientific content and visual style separate.
Input|Purpose
Complete source text|Scientific authority
Section-specific text|Communication objective
Generated prompt|Graphic content and composition
Reference image|Visual style
Container dimensions|Aspect ratio and space constraints
Viewing distance|Legibility requirements

The reference image can establish color palette, line weights, illustration style, shading, typography and visual complexity without determining the scientific content.

# Post-generation evaluation
Given your poster-layout and image-legibility requirements, I would subsequently evaluate each generated graphic against the following criteria:
Criterion|Evaluation objective
---|---
Scientific fidelity|Consistency with the original source
Section relevance|Support for the section-specific text
Information value|Whether the graphic improves communication
Visual complexity|Whether unnecessary detail is present
Physical legibility|Discernibility at rendered dimensions and viewing distance
Graphical consistency|Compatibility with other poster graphics
Textual accuracy|Correctness of labels and annotations
Data fidelity|Accurate representation of quantitative values

Graphics failing validation could be regenerated using a revised prompt containing the identified deficiencies. Scientific inaccuracies should require correction rather than merely contribute to a lower aggregate score.

# Separation of Responsibilities
Treat the reasoning model as a scientific graphic designer and the image-generation model as its renderer. 
This separation provides considerably more control over scientific accuracy, graphic selection, visual consistency and automated poster layout.

# Limitations and human oversight
The important limitation is that neither prompt generation nor subsequent AI-based validation guarantees scientific accuracy. 
Quantitative charts should be rendered programmatically from verified data, and scientifically consequential illustrations should remain subject to human review.