"""Module to ease typesafe access in dicts."""

from typing import Any


def validate_get_or_raise[T](data: dict[str, Any], key: str, typ: type[T]) -> T:  # pyright: ignore[reportExplicitAny]
    """Get a value from an Any-dictionary in a type-safe way.

    If the key is not present, or the type is wrong, a TypeError will be raised.

    Args:
        data: The dictionary
        key: The key to find in the dictionary
        typ: required type of the value

    Returns:
        The value corresponding to the key or `None` if the key is not present, or the value has
        the wrong type.

    Raises:
        TypeError: If the type is wrong, or the value is not present.
    """
    value: T | None = data.get(key)
    if type(value) is not typ or value is None:
        raise TypeError
    return value


def validate_get_or_None[T](data: dict[str, Any], key: str, typ: type[T]) -> T | None:  # pyright: ignore[reportExplicitAny]
    """Get a value from an Any-dictionary in a type-safe way.

    If the key is not present, or the type is wrong, None will be returned.

    Args:
        data: The dictionary
        key: The key to find in the dictionary
        typ: required type of the value

    Returns:
        The value corresponding to the key or `None` if the key is not present, or the value has
        the wrong type.

    """
    value: T | None = data.get(key)
    if type(value) is not typ:
        return None
    return value


def validate_get[T](data: dict[str, Any], key: str, fallback: T, typ: type[T]) -> T:  # pyright: ignore[reportExplicitAny]
    """Get a value from an Any-dictionary in a type-safe way.

    If the key is not present, or the type is wrong, the fallbackvalue will be returned.

    Args:
        data: The dictionary
        key: The key to find in the dictionary
        fallback: Fallback value
        typ: required type of the value

    Returns:
        The value corresponding to the key or `fallback` if the key is not present, or the value has
        the wrong type.

    """
    value: T = data.get(key, fallback)  # pyright: ignore[reportAny]
    if type(value) is not typ:
        return fallback
    return value
