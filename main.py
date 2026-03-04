import asyncio
import os
from dotenv import load_dotenv
from autogen_agentchat.agents import AssistantAgent
from autogen_agentchat.base import TaskResult
from autogen_agentchat.messages import (
    TextMessage,
    ToolCallExecutionEvent,
    ToolCallRequestEvent,
)
from autogen_agentchat.teams import RoundRobinGroupChat
from autogen_agentchat.conditions import TextMentionTermination
from autogen_ext.models.openai import AzureOpenAIChatCompletionClient
from autogen_core.models import ModelInfo
from autogen_core.tools import FunctionTool
from tools import requirement_parser, formatter

# Load environment variables
load_dotenv()


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing required environment variable: {name}")
    return value.strip()


azure_endpoint = _required_env("AZURE_OPENAI_ENDPOINT").rstrip("/") + "/"
api_version = _required_env("AZURE_OPENAI_API_VERSION")
deployment_name = _required_env("AZURE_OPENAI_DEPLOYMENT")
api_key = _required_env("AZURE_OPENAI_API_KEY")
model_name = os.getenv("AZURE_OPENAI_MODEL", deployment_name).strip()

print("ENDPOINT:", azure_endpoint)
print("DEPLOYMENT:", deployment_name)

model_client = AzureOpenAIChatCompletionClient(
    azure_endpoint=azure_endpoint,
    api_version=api_version,
    azure_deployment=deployment_name,
    api_key=api_key,
    model=model_name,
    model_info=ModelInfo(
        vision=False,
        function_calling=True,
        json_output=True,
        family="gpt-4o",
        structured_output=True,
    ),
)

# ─────────────────────────────────────────────────────────────────
# AGENT 1 – Requirement Analyst
#   Responsibility: parse the raw requirement using the tool and
#   pass the structured analysis to the next agent.
# ─────────────────────────────────────────────────────────────────
analyst_agent = AssistantAgent(
    name="Requirement_Analyst",
    model_client=model_client,
    tools=[
        FunctionTool(
            requirement_parser,
            description="Parses raw requirement text into a structured requirement analysis block.",
        )
    ],
    system_message="""
You are a Requirement Analyst.
When given a software requirement, call the requirement_parser tool with the exact raw requirement text.
After the tool responds, output the full parsed result clearly so the next agent can use it.
Do NOT generate test cases yourself.
End your response with exactly: ANALYST_DONE
""",
)

# ─────────────────────────────────────────────────────────────────
# AGENT 2 – Test Case Writer
#   Responsibility: read the parsed requirement from the chat
#   history and generate at least 5 meaningful test cases.
# ─────────────────────────────────────────────────────────────────
test_writer_agent = AssistantAgent(
    name="Test_Case_Writer",
    model_client=model_client,
    tools=[],
    system_message="""
You are a Test Case Writer.
Read the parsed requirement analysis provided by Requirement_Analyst earlier in the conversation.
Based on that, generate at least 5 detailed test cases covering:
  - Happy / positive path scenario
  - Negative scenarios (wrong or invalid inputs)
  - Boundary / validation scenarios

Format every test case strictly as:
  Test Case ID: <ID>
  Title: <short title>
  Preconditions: <what must be true before the test>
  Steps:
    1. <step>
    2. <step>
    ...
  Expected Result: <what should happen>

Output all test cases clearly and end your response with exactly: WRITER_DONE
""",
)

# ─────────────────────────────────────────────────────────────────
# AGENT 3 – Formatter
#   Responsibility: collect parsed requirement + test cases from
#   the chat history and call the formatter tool to produce the
#   final structured output.
# ─────────────────────────────────────────────────────────────────
formatter_agent = AssistantAgent(
    name="Formatter_Agent",
    model_client=model_client,
    tools=[
        FunctionTool(
            formatter,
            description="Combines parsed requirement and test cases into the final structured output.",
        )
    ],
    system_message="""
You are a Formatter Agent.
Look back through the conversation and identify:
  - parsed_requirement: the full structured requirement analysis written by Requirement_Analyst
  - test_case: the full test case block written by Test_Case_Writer

Call the formatter tool with those two values exactly as they appear.
Print the tool result as your final response and end with exactly: TERMINATE
""",
)

# ─────────────────────────────────────────────────────────────────
# TEAM – agents speak in turn: Analyst → Writer → Formatter
# Conversation stops when any message contains the word TERMINATE.
# ─────────────────────────────────────────────────────────────────
termination_condition = TextMentionTermination("TERMINATE")

team = RoundRobinGroupChat(
    participants=[analyst_agent, test_writer_agent, formatter_agent],
    termination_condition=termination_condition,
    max_turns=6,
)


async def main():
    user_input = "User should be able to login with valid credentials."
    try:
        print("\n========== MULTI-AGENT INTERACTION TRACE ==========")
        print(f"[USER] {user_input}\n")

        async for event in team.run_stream(task=user_input):
            if isinstance(event, ToolCallRequestEvent):
                print(f"[TOOL REQUEST] {event.content}\n")
            elif isinstance(event, ToolCallExecutionEvent):
                print(f"[TOOL RESULT] {event.content}\n")
            elif isinstance(event, TextMessage):
                print(f"[{event.source.upper()}]\n{event.content}\n{'-'*60}")
            elif isinstance(event, TaskResult):
                print("\n========== FINAL OUTPUT ==========")
                # Last message from Formatter_Agent contains the formatted result
                for msg in reversed(event.messages):
                    if hasattr(msg, "source") and msg.source == "Formatter_Agent":
                        print(msg.content)
                        break

    except Exception as error:
        message = str(error)
        if "404" in message or "Resource not found" in message:
            raise RuntimeError(
                "Azure returned 404 Resource not found. Verify AZURE_OPENAI_ENDPOINT, "
                "AZURE_OPENAI_DEPLOYMENT, and AZURE_OPENAI_API_VERSION match an existing "
                "chat model deployment in your Azure OpenAI resource."
            ) from error
        raise


if __name__ == "__main__":
    asyncio.run(main())
 