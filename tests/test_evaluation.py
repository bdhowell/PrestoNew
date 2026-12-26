import json
import os
import unittest
from unittest.mock import Mock, patch

import evaluation


def parsed_response() -> Mock:
    section = {
        "rating": "somewhat", "explanation": "Explained.",
        "criteria": {
            "relevance": "r", "technical_accuracy": "t", "specificity": "s",
            "completeness": "c", "evidentiary_support": "e",
            "potential_for_misinterpretation": "p",
        },
        "supported_elements": [], "limitations": [], "suggested_improvements": [],
    }
    result = evaluation.EvaluationResponse.model_validate({
        "image_analysis": {
            "classification": "image", "math_expressions": [], "type": "t",
            "description": "d", "research_context": "c",
        },
        "evaluations": {"materials_and_methods": section, "results": section},
    })
    return Mock(output_parsed=result)


class EvaluateImageTests(unittest.TestCase):
    def test_source_text_comes_before_the_image_so_it_can_be_cached(self) -> None:
        client = Mock()
        client.responses.parse.return_value = parsed_response()
        evaluation.evaluate_image("data:image/png;base64,AAAA", "Paper", "Methods", "Results", client=client)
        content = client.responses.parse.call_args.kwargs["input"][0]["content"]
        self.assertEqual([part["type"] for part in content], ["input_text", "input_image"])
        self.assertEqual(json.loads(content[0]["text"])["general_text"], "Paper")
        self.assertEqual(content[1]["image_url"], "data:image/png;base64,AAAA")

    def test_formula_latex_is_sent_in_place_of_the_image(self) -> None:
        client = Mock()
        client.responses.parse.return_value = parsed_response()
        result = evaluation.evaluate_image(
            "", "Paper", "Methods", "Results", client=client, latex=r" E=mc^2 ",
        )
        content = client.responses.parse.call_args.kwargs["input"][0]["content"]
        self.assertEqual([part["type"] for part in content], ["input_text", "input_text"])
        self.assertTrue(content[1]["text"].startswith(evaluation.LATEX_IN_PLACE_OF_IMAGE))
        self.assertTrue(content[1]["text"].endswith("E=mc^2"))
        # The source's LaTeX is kept whatever the model answers.
        self.assertEqual(result.image_analysis.classification, evaluation.ImageClassification.math_expression)
        self.assertEqual(result.image_analysis.math_expressions, ["E=mc^2"])

    def test_reasoning_effort_is_low_unless_configured(self) -> None:
        for environment, expected in (({}, {"effort": "low"}),
                                      ({"OPENAI_EVALUATE_REASONING_EFFORT": "medium"}, {"effort": "medium"}),
                                      ({"OPENAI_EVALUATE_REASONING_EFFORT": ""}, None)):
            with self.subTest(environment=environment), patch.dict(os.environ, environment, clear=False):
                if not environment:
                    os.environ.pop("OPENAI_EVALUATE_REASONING_EFFORT", None)
                client = Mock()
                client.responses.parse.return_value = parsed_response()
                evaluation.evaluate_image("data:image/png;base64,AAAA", "Paper", "Methods", "Results",
                                          client=client)
                self.assertEqual(client.responses.parse.call_args.kwargs.get("reasoning"), expected)

    def test_blank_latex_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            evaluation.evaluate_image("data:image/png;base64,AAAA", "Paper", "Methods", "Results",
                                      client=Mock(), latex="  ")


if __name__ == "__main__":
    unittest.main()
