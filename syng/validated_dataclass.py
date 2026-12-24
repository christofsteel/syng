"""Module exposing validatable deserializable dataclasses."""

# pyright: reportAny=false, reportExplicitAny=false
from dataclasses import MISSING, dataclass, fields
from types import GenericAlias
from typing import Any, Self, get_args, get_origin


@dataclass
class ValidatedDataClass:
    """Baseclass for dataclasses with validation."""

    @staticmethod
    def __check_field(name: str, typ: type | str | GenericAlias, data: Any) -> tuple[bool, str]:
        if isinstance(typ, type):
            if not isinstance(data, typ):
                return (False, f"Field {name} has type {type(data)}, expected {typ}")
            return (True, "")
        elif isinstance(typ, str):
            raise ValueError("str types not supported")
        elif get_origin(typ) is list:
            if not isinstance(data, list):
                return (False, f"Field {name} has type {type(data)}, expected {typ}")
            for index, elem in enumerate(data):  # pyright: ignore[reportUnknownArgumentType, reportUnknownVariableType]
                valid, error = ValidatedDataClass.__check_field(
                    f"{name}[{index}]", get_args(typ)[0], elem
                )
                if not valid:
                    return (valid, error)
            return (True, "")
        elif get_origin(typ) is type(int | str):
            valid = any(
                ValidatedDataClass.__check_field(name, inner_type, data)[0]
                for inner_type in get_args(typ)
            )
            if not valid:
                return (False, f"Field {name} has type {type(data)}, expected {typ}")
            return (True, "")

        else:
            raise ValueError(f"Unknown type {typ} for field {name}")

    @classmethod
    def deserialize(cls, data: dict[str, Any]) -> Self:
        """Load a dataclass from a dictionary, validating each attribute.

        Arguments:
            data: Dictionary of arguments

        Returns:
            Instance of the dataclass with data from data.

        Raises:
            TypeError:
                If a given field does not validate correctly
            KeyError:
                If a field is missing
        """
        for field in fields(cls):
            try:
                field_data = data[field.name]
            except KeyError as e:
                if field.default == MISSING:
                    raise e
                field_data = field.default
            valid, error = cls.__check_field(field.name, field.type, field_data)
            if not valid:
                raise TypeError(error)

        return cls(**data)
