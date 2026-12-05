# Auto-layout Algorithm

## Storage Requirements

New table field: `attributes jsonb`

### Attributes and Defaults

List spacing - `listSpacing float 1.5` # 0 means list items are not separated
Sentence spacing - `sentenceSeparation float 1.5` # 0 means sentences are not separated
Line spacing - `lineSpacing float 1.5` # line spacing multiplier
Side margins - `sideMargins float 1.0` # side margin multiplier

Move `more_information` to sections
Move `more_information_qr_code` to sources (?)

## Degrees of Freedom

1. Resizing blocks (depends upon template)
      - Pane resizing
        - Results pane
        - Methods pane
        - Conclusions pane
        - Introduction pane
        - Abstract pane
2. Font size (75% to 125%)
3. Line spacing (controlled by `line_spacing` variable)
4. `<br class="list-separation">`     tag display style (controlled by changing from 'block' to 'none' and vice versa)
5. `<br class="sentence-separation">` tag display style (controlled by changing from 'block' to 'none' and vice versa)
6. `<br class="sentence-separation">` tag vertical spacing (controlled by `sentence_separation` variable)
7. Graphic size adjustment (controlled by `graphic_size` variable)


# State Constants for Auto-layout Adjustments




def find_insertion_point(layout, section: str, graphic):
    # Look for the appropriate place to insert the graphic within the section
    # Breakddown sentence 
    # Implement logic to find the insertion point for the graphic in the given section
    
    # A vision-capable OpenAI API model can analyze an image and its associated scientific poster section and identify the semantically optimal insertion point at either a paragraph or a sentence boundary.

    # The model can consider:
    # What the image depicts, including charts, diagrams, photographs, and their embedded labels.
    # Where the text introduces the subject illustrated by the image.
    # Where the image provides supporting evidence for a scientific assertion.
    # Whether inserting the image would disrupt the continuity of an argument or explanation.
    # Whether a sentence boundary or paragraph boundary would be more appropriate.

    # Separate semantic placement from geometric layout optimization. 
    # The API determines where the image belongs in the narrative, while your layout algorithm determines how to accommodate it physically within the container.
    #     1. Identify candidate insertion points
    #         Rather than asking the model to return a character offset, identify and uniquely label every permissible insertion point before submitting the text.

    #     2. Construct the placement prompt
    PLACEMENT_PROMPT = """
You are evaluating the placement of a scientific graphic
within a section of a scientific presentation poster.

Analyze the supplied graphic and sectional text.

The text contains uniquely identified candidate insertion
points at sentence and paragraph boundaries.

Evaluate each insertion point according to:

1. Semantic proximity to the subject of the graphic.
2. Proximity to statements illustrated or supported by
   the graphic.
3. Preservation of narrative continuity.
4. Whether sufficient explanatory context precedes
   the graphic.
5. Whether the placement facilitates comprehension.
6. Preference for paragraph boundaries over sentence
   boundaries when otherwise approximately equivalent.

Assign each candidate a suitability score from 0 to 100.

Identify the preferred insertion point and explain
your selection.

If the graphic is not sufficiently relevant to the
section, indicate that no placement is recommended.

Do not rewrite or modify the sectional text.
Do not invent insertion points.
Do not consider geometric layout, image dimensions,
or available physical space.
"""

    # Have the API evaluate all candidate insertion points, rather than return only the preferred one.

    # Exaple response:

    ```json
{
  "image_id": "figure_001",
  "section_id": "results",
  "placement_recommended": true,
  "preferred_boundary": "B2",
  "candidates": [
    {
      "boundary_id": "B2",
      "boundary_type": "paragraph",
      "score": 96,
      "reason": "Immediately follows the findings illustrated by the graph."
    },
    {
      "boundary_id": "B1",
      "boundary_type": "sentence",
      "score": 82,
      "reason": "Relevant but precedes the primary experimental finding."
    },
    {
      "boundary_id": "B3",
      "boundary_type": "sentence",
      "score": 35,
      "reason": "Interrupts discussion of nutrient availability."
    },
    {
      "boundary_id": "B4",
      "boundary_type": "paragraph",
      "score": 28,
      "reason": "Too far removed from the relevant findings."
    }
  ]
}



```

This approach integrates particularly well with existing constraints:
- Predetermined left, right, or centered graphic alignment.
- Fixed text font size.
- Minimum graphic visibility at three feet.
- Maximum 40% unoccupied container area.
- No container overflow.

If the highest-ranked insertion point produces an unacceptable geometric layout, try the next highest-ranked point.

An important advantage of this architecture is that resizing the sectional container need not trigger another API call.

The semantic rankings can be cached and reused whenever the container is resized or the graphic alignment changes. 
A new semantic evaluation is necessary only when the graphic or sectional text changes sufficiently to invalidate those rankings.

This makes the API responsible for editorial judgment and your deterministic layout algorithm responsible for physical presentation, without requiring the model to perform either browser rendering or geometric calculations.


```
