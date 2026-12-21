from copy import deepcopy

from jsonschema import Draft202012Validator


class LanMessageValidator:

    def __init__(self, schema):

        self.full = Draft202012Validator(schema)
        self.fast = None

        reduced_schema = deepcopy(schema)

        for branch in reduced_schema["oneOf"]:

            properties = branch["properties"]

            if properties["type"]["const"] != "task.result":
                continue

            iterations = (
                properties["payload"]
                ["properties"]["iterations"]
            )

            expected = {
                "type": "integer",
                "minimum": 0,
                "maximum": 4096
            }

            # Enable optimization only for the known schema.
            if iterations.get("items") != expected:
                return

            # Pixel values are checked separately.
            del iterations["items"]

            self.fast = Draft202012Validator(
                reduced_schema
            )

            break

    def validate(self, message):

        # Preserve the existing validator for other messages.
        if (
            self.fast is None
            or not isinstance(message, dict)
            or message.get("type") != "task.result"
        ):
            return self.full.validate(message)

        payload = message.get("payload")

        if not isinstance(payload, dict):
            return self.full.validate(message)

        pixels = payload.get("iterations")

        if not isinstance(pixels, list):
            return self.full.validate(message)

        if not 1 <= len(pixels) <= 4096:
            return self.full.validate(message)

        # Fast pixel validation.
        valid_pixels = all(
            type(value) is int
            and 0 <= value <= 4096
            for value in pixels
        )

        if not valid_pixels:
            # Preserve original schema behavior.
            return self.full.validate(message)

        # Validate all remaining protocol requirements.
        return self.fast.validate(message)
