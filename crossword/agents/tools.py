from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage, HumanMessage
from langchain_core.tools import BaseTool, tool
from langgraph.types import Command

from crossword.adapters.base_search import BaseSearch
from crossword.adapters.vector_db import VectorDB
from crossword.business_logic.crossword_builder import CrossWordBuilder
from crossword.common.logger import create_logger

logger = create_logger(__name__)

PREVIEW_CHARS = 500
TOP_K_FACTS = 3


def build_search_tool(search: BaseSearch, vector_db: VectorDB, name: str, description: str) -> BaseTool:
    """
    Builds a search tool for any search source.

    All search tools are built here, so that every source indexes its results in the vector db right after the
    search. Indexing there instead of in lookup_facts means each result is embedded once, when it is found,
    and not again by every parallel lookup_facts call. A new search source only needs a BaseSearch and a call
    to this builder to be indexed too.
    """

    @tool(name, description=description)
    def search_tool(query: str, runtime: ToolRuntime) -> Command:
        logger.info(f'[TOOL CALL] {name}: {query}')
        runtime.stream_writer({'status': f'Searching: {query}'})
        results = search.search(query)
        vector_db.insert(results)
        return Command(update={
            'search_results': {result.id: result for result in results},
            'messages': [ToolMessage(
                "\n\n".join(f"# {result.title}\n{result.content[:PREVIEW_CHARS]}" for result in results)
                or "No results.",
                tool_call_id=runtime.tool_call_id
            )],
        })

    return search_tool


def build_lookup_facts_tool(vector_db: VectorDB) -> BaseTool:

    @tool
    def lookup_facts(query: str, runtime: ToolRuntime) -> str:
        """Retrieve the most relevant passages for a specific question from everything found so far with wikipedia_search and web_search_tool."""
        logger.info(f'[TOOL CALL] lookup_facts: {query}')
        runtime.stream_writer({'status': f'Looking up: {query}'})
        search_results = runtime.state.get('search_results', {})
        documents = vector_db.query(query, result_ids=list(search_results))[:TOP_K_FACTS]
        if not documents:
            return "No facts found. Search with wikipedia_search or web_search_tool first."
        return "\n\n---\n\n".join([d.model_dump_json() for d in documents])

    return lookup_facts


def build_create_quiz_tool(quiz_agent, crossword_builder: CrossWordBuilder):

    @tool
    def create_quiz(query: str, runtime: ToolRuntime) -> Command:
        """
        Receives a query and invokes the quiz_agent to create a crossword  out of it.
        """

        logger.info(f'[TOOL CALL] create_quiz: {query}')
        runtime.stream_writer({'status': 'Researching the topic and building your crossword...'})
        qa_pairs = quiz_agent.invoke({'messages': HumanMessage(content=query)})
        quiz = qa_pairs['structured_response']
        logger.info(f'[TOOL CALL] Quiz created with {len(quiz.items) if quiz is not None else str(None)} questions')

        if quiz is None:
            return Command(
                update={
                    'messages': [ToolMessage('Could not create a crossword for this topic. '
                                             'Tell the user and ask them to rephrase or pick a different topic.',
                                             tool_call_id=runtime.tool_call_id)],
                }
            )

        return Command(
            update={
                'messages': [ToolMessage('quiz_agent called', tool_call_id=runtime.tool_call_id)],
                'quiz': quiz,
                'crossword': crossword_builder.build(quiz),
            }
        )

    return create_quiz


def build_check_query_is_ok_for_crossword_tool(query_checker_agent):

    @tool
    def check_query_is_ok_for_crossword(query: str, runtime: ToolRuntime) -> Command:
        """
        A function that checks whether the user query contains enough information in order to create
        a valid and interesting crossword/quiz.
        """
        logger.info(f'[TOOL CALL] check_query: {query}')
        runtime.stream_writer({'status': 'Checking the topic...'})
        query_validation = query_checker_agent.invoke({'messages': HumanMessage(content=query)})

        query_check = query_validation['structured_response']
        is_ok = query_check.is_ok()

        tool_message = 'User query is fine for creating a crossword.' \
            if is_ok \
            else (f'User query is not fine for creating a crossword. '
                  f'Possible interpretations: {query_check.interpretations}. '
                  f'Ask the user this clarifying question: {query_check.clarifying_question}')

        logger.info(f'[TOOL CALL] check_query: {query}, is_ok: {is_ok}')
        return Command(
            update={
                'messages': [
                    ToolMessage(tool_message, tool_call_id=runtime.tool_call_id)
                ]
            }
        )

    return check_query_is_ok_for_crossword

