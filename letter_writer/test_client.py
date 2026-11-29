from letter_writer.client import get_client
from letter_writer.clients.base import ModelVendor, ModelRole
import logging
import os
import pytest
from dotenv import load_dotenv

load_dotenv()
logger = logging.getLogger(__name__)

# These call the real vendor APIs and cost money: opt-in only (LW_LIVE_API_TESTS=1).
live_api = pytest.mark.skipif(
    os.getenv("LW_LIVE_API_TESTS") != "1", reason="live API call; set LW_LIVE_API_TESTS=1 to run"
)

# Test data
SYSTEM_PROMPT = "You are a helpful assistant. Keep responses brief and to the point."
USER_MESSAGE = "Hello, how are you today?"

@live_api
def test_openai_client_tiny_no_search():
    """Test OpenAI client with tiny model without search"""
    client = get_client(ModelVendor.OPENAI)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("OpenAI tiny no search response: %s...", response[:100])

@live_api
def test_openai_client_tiny_with_search():
    """Test OpenAI client with tiny model with search"""
    client = get_client(ModelVendor.OPENAI)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("OpenAI tiny with search response: %s...", response[:100])

@live_api
def test_anthropic_client_tiny_no_search():
    """Test Anthropic client with tiny model without search"""
    client = get_client(ModelVendor.ANTHROPIC)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Anthropic tiny no search response: %s...", response[:100])

@live_api
def test_anthropic_client_tiny_with_search():
    """Test Anthropic client with tiny model with search"""
    client = get_client(ModelVendor.ANTHROPIC)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Anthropic tiny with search response: %s...", response[:100])

@live_api
def test_gemini_client_tiny_no_search():
    """Test Gemini client with tiny model without search"""
    client = get_client(ModelVendor.GEMINI)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Gemini tiny no search response: %s...", response[:100])

@live_api
def test_gemini_client_tiny_with_search():
    """Test Gemini client with tiny model with search"""
    client = get_client(ModelVendor.GEMINI)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Gemini tiny with search response: %s...", response[:100])

@live_api
def test_mistral_client_tiny_no_search():
    """Test Mistral client with tiny model without search"""
    # Skip if MISTRAL_API_KEY is not set
    if not os.getenv("MISTRAL_API_KEY"):
        pytest.skip("MISTRAL_API_KEY not set")
    
    client = get_client(ModelVendor.MISTRAL)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Mistral tiny no search response: %s...", response[:100])

@live_api
def test_mistral_client_tiny_with_search():
    """Test Mistral client with tiny model with search"""
    # Skip if MISTRAL_API_KEY is not set
    if not os.getenv("MISTRAL_API_KEY"):
        pytest.skip("MISTRAL_API_KEY not set")
    
    client = get_client(ModelVendor.MISTRAL)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Mistral tiny with search response: %s...", response[:100])

@live_api
def test_grok_client_tiny_no_search():
    """Test Grok client with tiny model without search"""
    # Skip if XAI_API_KEY is not set
    if not os.getenv("XAI_API_KEY"):
        pytest.skip("XAI_API_KEY not set")
    
    client = get_client(ModelVendor.GROK)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Grok tiny no search response: %s...", response[:100])

@live_api
def test_grok_client_tiny_with_search():
    """Test Grok client with tiny model with search (should warn and proceed without search)"""
    # Skip if XAI_API_KEY is not set
    if not os.getenv("XAI_API_KEY"):
        pytest.skip("XAI_API_KEY not set")
    
    client = get_client(ModelVendor.GROK)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("Grok tiny with search response: %s...", response[:100])

@live_api
def test_deepseek_client_tiny_no_search():
    """Test DeepSeek client with tiny model without search"""
    client = get_client(ModelVendor.DEEPSEEK)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=[USER_MESSAGE],
        search=False
    )
    assert response is not None
    assert len(response) > 0
    logger.info("DeepSeek tiny no search response: %s...", response[:100])

@live_api
def test_deepseek_client_tiny_with_search():
    
    client = get_client(ModelVendor.DEEPSEEK)
    response = client.call(
        model_role=ModelRole.EXTRACTION,
        system=SYSTEM_PROMPT,
        user_messages=["What are the latest news about AI?"],
        search=True
    )
    assert response is not None
    assert len(response) > 0
    logger.info("DeepSeek tiny with search response: %s...", response[:100])

def test_client_factory(monkeypatch):
    """Test that get_client returns the correct client type for each vendor (no calls are made)"""
    for key in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        if not os.getenv(key):
            monkeypatch.setenv(key, "test-key-not-used")
    # Without the harness CLIs (as in the backend container) Anthropic and Grok are their APIs.
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: None)
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: None)
    openai_client = get_client(ModelVendor.OPENAI)
    assert type(openai_client).__name__ == "OpenAIClient"
    
    anthropic_client = get_client(ModelVendor.ANTHROPIC)
    assert type(anthropic_client).__name__ == "ClaudeClient"
    
    gemini_client = get_client(ModelVendor.GEMINI)
    assert type(gemini_client).__name__ == "GeminiClient"
    
    # Test Mistral only if API key is available
    if os.getenv("MISTRAL_API_KEY"):
        mistral_client = get_client(ModelVendor.MISTRAL)
        assert type(mistral_client).__name__ == "MistralClient"
    
    # Test Grok only if API key is available
    if os.getenv("XAI_API_KEY"):
        grok_client = get_client(ModelVendor.GROK)
        assert type(grok_client).__name__ == "GrokClient"


def test_a_model_we_have_through_a_harness_never_goes_through_its_api(monkeypatch):
    monkeypatch.setattr("letter_writer.clients.claude_code.claude_binary", lambda: "/usr/bin/claude")
    monkeypatch.setattr("letter_writer.clients.cursor.cursor_binary", lambda: "/usr/bin/cursor-agent")
    assert type(get_client(ModelVendor.ANTHROPIC)).__name__ == "ClaudeCodeClient"
    assert type(get_client(ModelVendor.GROK)).__name__ == "CursorClient"
