"""JSON Schema declarations and normalization shared by project tools."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Param:
    type: str
    description: str
    required: bool = True
    enum: tuple | None = None
    minimum: int | None = None
    maximum: int | None = None
    max_length: int | None = None
    default: object = None
    items: "Param | dict[str, Param] | None" = None
    advertised: bool = True
    min_length: int | None = None

    def schema(self):
        result = {"type": self.type, "description": self.description}
        for key, value in (("enum", list(self.enum) if self.enum else None),
                           ("minimum", self.minimum), ("maximum", self.maximum),
                           ("minLength", self.min_length), ("maxLength", self.max_length)):
            if value is not None:
                result[key] = value
        if self.type == "array":
            result["items"] = self.items.schema()
            for key, bound in (("minimum", "minItems"), ("maximum", "maxItems")):
                if key in result:
                    result[bound] = result.pop(key)
        if self.type == "object":
            result.update(object_schema(self.items))
        return result

    def normalize(self, key, value):
        if self.type == "integer":
            if type(value) is float and value.is_integer():
                value = int(value)
            if isinstance(value, str) and len(value.strip()) <= 32:
                try:
                    value = int(value.strip(), 10)
                except ValueError:
                    pass
            bounds = "an integer"
            if self.minimum is not None and self.maximum is not None:
                bounds += f" between {self.minimum} and {self.maximum}"
            elif self.minimum is not None:
                bounds += f" of at least {self.minimum}"
            elif self.maximum is not None:
                bounds += f" of at most {self.maximum}"
            if (type(value) is not int or self.minimum is not None and value < self.minimum
                    or self.maximum is not None and value > self.maximum):
                example = f", got {value[:32]!r}" if isinstance(value, str) and value.isalpha() else ""
                raise ValueError(f"`{key}` must be {bounds}{example}.")
        elif self.type == "boolean":
            if isinstance(value, str) and value.lower() in ("true", "false"):
                value = value.lower() == "true"
            if type(value) is not bool:
                raise ValueError(f"`{key}` must be a boolean.")
        elif self.type == "string":
            if not isinstance(value, str) or "\x00" in value:
                raise ValueError(f"`{key}` must be text without null characters.")
            if self.min_length is not None and len(value.strip()) < self.min_length:
                raise ValueError(f"`{key}` must contain at least {self.min_length} characters.")
            if self.max_length is not None and len(value) > self.max_length:
                raise ValueError(f"`{key}` must contain at most {self.max_length} characters.")
        elif self.type == "array":
            if not isinstance(value, list):
                raise ValueError(f"`{key}` must be an array.")
            if (self.minimum is not None and len(value) < self.minimum
                    or self.maximum is not None and len(value) > self.maximum):
                raise ValueError(f"`{key}` has an invalid item count (min {self.minimum}, max {self.maximum}).")
            value = [self.items.normalize(f"{key}[{index}]", item) for index, item in enumerate(value)]
        elif self.type == "object":
            value = normalize_object(self.items, value, key)
        if self.enum is not None and value not in self.enum:
            raise ValueError(f"`{key}` must be one of: {', '.join(map(str, self.enum))}.")
        return value


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    params: dict[str, Param]
    modes: frozenset[str]
    mutates_files: bool = False

    def schema(self):
        return {"name": self.name, "description": self.description,
                "parameters": object_schema(self.params)}


def object_schema(params):
    return {"type": "object",
            "properties": {key: param.schema() for key, param in params.items() if param.advertised},
            "required": [key for key, param in params.items() if param.required and param.advertised]}


def normalize_object(params, args, label="Tool arguments"):
    if not isinstance(args, dict):
        raise ValueError(f"{label} must be an object.")
    if any(key not in params for key in args):
        raise ValueError(f"{label} contains an unknown key. Accepted keys: {', '.join(params) or 'none'}.")
    result = {}
    for key, param in params.items():
        if key in args:
            result[key] = param.normalize(key, args[key])
        elif param.required:
            raise ValueError(f"Missing required argument `{key}`.")
        elif param.default is not None:
            result[key] = param.default
    return result
