from html.parser import HTMLParser


# state constants

FONT_SIZE_GROWING = 1
FONT_SIZE_SHRINKING = 2

LINE_SPACING_INCREASING = 3
LINE_SPACING_DECREASING = 4

SENTENCE_SEPARATION_INCREASING = 5
SENTENCE_SEPARATION_DECREASING = 6

BR_DISPLAY_BLOCK = 7
BR_SPACING_INCREASING = 8
BR_SPACING_DECREASING = 9

RESULTS_GRAPHIC_GROWING = 10
RESULTS_GRAPHIC_SHRINKING = 11

METHODS_GRAPHIC_GROWING = 12
METHODS_GRAPHIC_SHRINKING = 13



def compute_space(layout, section: str):
    # Use playwright to compute the available space for the section
    # If the section contains a graphic, compute the graphics's space
    # Returns the dimensional, graphical, and unoccupied space for the section
    dimensional_space = compute_dimensional_space(layout, section)
    graphical_space = compute_graphical_space(layout, section)
    unoccupied_space = dimensional_space - graphical_space
    return dimensional_space, graphical_space, unoccupied_space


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

    # {
    # {
    #   "image_id": "figure_001",
    #   "section_id": "results",
    #   "placement_recommended": true,
    #   "preferred_boundary": "B2",
    #   "candidates": [
    #    {
    #   "boundary_id": "B2",
    #   "boundary_type": "paragraph",
    #   "score": 96,
    #   "reason": "Immediately follows the findings illustrated by the graph."
    # },
    # {
    #   "boundary_id": "B1",
    #   "boundary_type": "sentence",
    #   "score": 82,
    #   "reason": "Relevant but precedes the primary experimental finding."
    # },
    # {
    #   "boundary_id": "B3",
    #   "boundary_type": "sentence",
    #   "score": 35,
    #   "reason": "Interrupts discussion of nutrient availability."
    # },
    # {
    #   "boundary_id": "B4",
    #   "boundary_type": "paragraph",
    #   "score": 28,
    #   "reason": "Too far removed from the relevant findings."
    # }
    # ]
    # }


def adjust_critical_section(layout, section: str):
    pass


def adjust_regular_section(layout, section: str):
    pass



def adjust_optional_section(layout, section: str):
    pass


def toggle_br_explosion(layout):
    # if layout['attributes']['explodebr'] is True then invert it.
    if 'explodebr' in layout['body'].get('class', ''):
        layout['body']['class'].remove('explodebr')
        return False

    layout['body'].setdefault('class', []).append('explodebr')
    return True

def find_suitable_graphic(layout, section: str):
    return None

def needs_graphic(layout, section: str):
    # determine the amount of free vertical space in the section
    # if more than 30% text

    # if not enough then check whether line spacing can be adjusted
    #   if can 
    # check how much vertical space is available in the section
    # if not enough then check whether sentences are expanded
    return True

def has_graphic(layout, section: str):
    class ImgFinder(HTMLParser):
        def __init__(self):
            super().__init__()
            self.found = False

        def handle_starttag(self, tag, attrs):
            if tag == "img":
                self.found = True

    parser = ImgFinder()
    parser.feed(layout[section])
    return parser.found



def autofit(layout):
    state = None

    adjustment = 0
    line_spacing = 1
    sentence_separation = 1
    font_size = 100 # percentage

    # change <br> tags from 'block' to 'none'
    # change <br> tag vertical spacing to 1px # rem? something else?

    while True:
        # Determine the current state of the layout and set the appropriate state constant

        for critical_section in ['Results', 'Materials and Methods']:
            adjust_critical_section(layout, critical_section)   


        for regular_section in ['Introduction', 'Discussion', 'Conclusion']:
            adjust_regular_section(layout, regular_section)


        for optional_section in ['Abstract', 'Acknowledgements', 'Literature Cited', 'Further Information']:
            adjust_optional_section(layout, optional_section)

        if state:
            # change <br> tags from 'none' to 'block' 
        elif state == BR_SPACING_INCREASING:
            sentence_separation += 1
            change <br> tag vertical spacing to sentence_separation


def autoposter(layout):
    graphic_size = 100 # percentage

    if not has_graphic(layout, 'Results'):
        if needs_graphic(layout, 'Results'):
            suitable_graphic = find_suitable_graphic(layout, 'Results')
            if suitable_graphic:
                find_insertion_point(layout, 'Results', suitable_graphic)
                results_space = compute_space(layout, 'Results')

        suitable_graphic = find_suitable_graphic(layout, 'Results')
        if suitable_graphic:
            find_insertion_point(layout, 'Results', suitable_graphic)
        

    if not has_graphic(layout, 'Methods'):
        method_space = compute_space(layout, 'Methods')
        
        suitable_graphic = find_suitable_graphic(layout, 'Methods')
        if suitable_graphic:
            find_insertion_point(layout, 'Methods', suitable_graphic)

    autofit(layout)
    