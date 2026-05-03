"""Response formatting utilities for API endpoints."""
from typing import Any, Dict, Optional
from rest_framework import status as http_status


class APIResponse:
    """Standard response envelope for API responses."""
    
    @staticmethod
    def success(data: Any, message: str = "", status_code: int = http_status.HTTP_200_OK) -> tuple:
        """
        Create a successful response.
        
        Returns:
            tuple: (response_dict, status_code)
        """
        response = {
            "success": True,
            "data": data,
        }
        if message:
            response["message"] = message
        return response, status_code
    
    @staticmethod
    def created(data: Any, message: str = "", status_code: int = http_status.HTTP_201_CREATED) -> tuple:
        """Create a resource created response."""
        response = {
            "success": True,
            "data": data,
        }
        if message:
            response["message"] = message
        return response, status_code
    
    @staticmethod
    def queued(data: Any, message: str = "Request queued for processing") -> tuple:
        """Resource accepted and queued for processing."""
        response = {
            "success": True,
            "data": data,
            "status": "queued",
        }
        if message:
            response["message"] = message
        return response, http_status.HTTP_202_ACCEPTED
    
    @staticmethod
    def duplicate(data: Any, message: str = "Duplicate request") -> tuple:
        """Duplicate request detected."""
        response = {
            "success": True,
            "data": data,
            "status": "duplicate",
        }
        if message:
            response["message"] = message
        return response, http_status.HTTP_200_OK
    
    @staticmethod
    def error(message: str, status_code: int = http_status.HTTP_400_BAD_REQUEST, error_code: str = None) -> tuple:
        """
        Create an error response.
        
        Returns:
            tuple: (response_dict, status_code)
        """
        response = {
            "success": False,
            "message": message,
        }
        if error_code:
            response["error_code"] = error_code
        return response, status_code
    
    @staticmethod
    def not_found(message: str = "Resource not found") -> tuple:
        """Resource not found response."""
        return APIResponse.error(message, http_status.HTTP_404_NOT_FOUND, "NOT_FOUND")
    
    @staticmethod
    def unauthorized(message: str = "Unauthorized") -> tuple:
        """Unauthorized response."""
        return APIResponse.error(message, http_status.HTTP_401_UNAUTHORIZED, "UNAUTHORIZED")
    
    @staticmethod
    def forbidden(message: str = "Forbidden") -> tuple:
        """Forbidden response."""
        return APIResponse.error(message, http_status.HTTP_403_FORBIDDEN, "FORBIDDEN")
    
    @staticmethod
    def validation_error(errors: Dict[str, Any], message: str = "Validation failed") -> tuple:
        """Validation error response."""
        response = {
            "success": False,
            "message": message,
            "errors": errors,
        }
        return response, http_status.HTTP_400_BAD_REQUEST
