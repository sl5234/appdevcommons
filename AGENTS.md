# Agent Best Practices and Anti-Patterns

## Best Practices

1. **Follow existing code style**: Match the project's patterns, naming conventions, and structure.
2. **Write comprehensive tests**: Create tests for all new functionality with good coverage.
3. **Use type hints**: Add type annotations for better code clarity and IDE support.
4. **Document with docstrings**: Include clear docstrings with Args, Returns, and Examples.
5. **Update package exports**: Add new classes/functions to `__init__.py` `__all__` list.
6. **Check dependencies**: Add required packages to `pyproject.toml` dependencies.
7. **Run tests before completion**: Verify all tests pass and check for linting errors.
8. **Use static methods when appropriate**: For utility classes that don't need instance state.

## Anti-Patterns

1. **Don't use if/else imports**: Avoid conditional imports based on runtime checks.
   ```python
   # ❌ Bad
   if some_condition:
       from module import Class
   else:
       from other_module import Class
   
   # ✅ Good - Use TYPE_CHECKING for type-only imports
   from typing import TYPE_CHECKING
   if TYPE_CHECKING:
       from mypy_boto3_kms import KMSClient
   ```

2. **Avoid trailing whitespaces and unnecessary indentation**: Keep code clean and consistent.
   ```python
   # ❌ Bad
   def function():
       return value  
   
   # ✅ Good
   def function():
       return value
   ```

