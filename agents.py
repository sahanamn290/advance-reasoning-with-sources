import os
from typing import Dict, Any, List
from langchain_openai import ChatOpenAI
from langchain_core.prompts import ChatPromptTemplate
from langchain_core.messages import SystemMessage, HumanMessage
from dotenv import load_dotenv

from state import AgentState, ResearchPlan, Feedback
from tools import ToolManager

load_dotenv()

# Initialize LLM
llm = ChatOpenAI(
    model="z-ai/glm-4.5-air:free",
    base_url="https://openrouter.ai/api/v1",
    api_key=os.getenv("OPENROUTER_API_KEY"),
    temperature=0,
    default_headers={
        "HTTP-Referer": "https://github.com/langchain-ai/langchain",
        "X-OpenRouter-Title": "Reasoning Agent",
    }
)

tools = ToolManager()

def check_memory_node(state: AgentState) -> AgentState:
    """Checks if the topic exists in Supabase memory."""
    log = f"Checking Memory for: {state['topic']}"
    print(f"--- {log} ---")

    existing_data = tools.check_memory(state['topic'])
    
    if existing_data:
        msg = "Memory Hit! Returning cached report."
        print(f"--- {msg} ---")
        return {
            **state, 
            "memory_hit": True, 
            "final_report": existing_data.get('content', {}).get('report', 'No report content found.') if isinstance(existing_data.get('content'), dict) else existing_data.get('content'),
            "logs": [f"--- {msg} ---"]
        }
    
    msg = "No Memory Found. Proceeding to Plan."
    print(f"--- {msg} ---")
    return {**state, "memory_hit": False, "logs": [log, f"--- {msg} ---"]}

def planner_node(state: AgentState) -> AgentState:
    """Generates a research plan based on the topic."""
    print("--- Planning Research ---")
    
    # Structured output binding
    planner_llm = llm.with_structured_output(ResearchPlan)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are a Senior Research Planner. Breakdown the user topic into 3-5 distinct, actionable search queries to gather comprehensive information."),
        ("human", "Topic: {topic}")
    ])
    
    chain = prompt | planner_llm
    
    try:
        plan: ResearchPlan = chain.invoke({"topic": state['topic']})
        return {**state, "plan": plan.queries, "research_data": [], "logs": ["--- Planning Research ---", f"Generated {len(plan.queries)} search queries."], "current_query_index": 0}
    except Exception as e:
        print(f"Planner failed: {e}")
        # Fallback query if planner fails
        from state import SearchQuery
        fallback_queries = [SearchQuery(query=state['topic'], rationale="Fallback search due to planner error.")]
        return {**state, "plan": fallback_queries, "research_data": [], "logs": ["--- Planning Research ---", f"Planner failed, using fallback query: {state['topic']}"], "current_query_index": 0}

def researcher_node(state: AgentState) -> AgentState:
    """Executes the research plan using Tavily and Firecrawl."""
    queries = state['plan']
    current_index = state.get('current_query_index', 0)
    
    if current_index >= len(queries):
        return {"logs": ["All queries completed."]}

    q = queries[current_index]
    log_buffer = [f"--- Researching Query {current_index + 1}/{len(queries)}: {q.query} ---"]
    print(f"Searching: {q.query}")
    
    try:
        results = tools.search_tavily(q.query)
        log_buffer.append(f"Found {len(results)} results from Tavily.")
    except Exception as e:
        print(f"Tavily failed: {e}")
        results = []
        log_buffer.append(f"Tavily search failed: {e}")
    
    new_data = []
    for result in results[:2]:
        content = result.get('content', '')
        url = result.get('url', '')
        
        new_data.append({
            "source": url,
            "content": content,
            "query": q.query
        })

    # Return only the updates. 
    # research_data is Annotated with add, so we return the list of NEW items.
    # logs is Annotated with add, so we return NEW logs.
    # current_query_index is overwritten.
    return {
        "research_data": new_data, 
        "logs": log_buffer,
        "current_query_index": current_index + 1
    }

def writer_node(state: AgentState) -> AgentState:
    """Synthesizes research data into a report."""
    print("--- Writing Draft ---")
    data_summary = "\n\n".join([f"Source: {d['source']}\nContent: {d['content']}" for d in state['research_data']])
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are a Professional Technical Writer. Synthesize the provided research data into a comprehensive Markdown report. \n\n"
                   "Follow these rules STRICTLY:\n"
                   "1. Start with a clear level 1 header (# Title) for the report title.\n"
                   "2. Use level 2 headers (## Section) for main sections and level 3 (### Subsection) for subsections.\n"
                   "3. Use bolding (**bold**) for key terms and important concepts.\n"
                   "4. Ensure there is a blank line between every paragraph and list item for proper spacing.\n"
                   "5. Use bullet points for lists of features or takeaways.\n"
                   "6. Cite sources inline using [Source Title](URL) format.\n"
                   "7. Add a 'References' section at the end.\n"
                   "8. Do NOT output raw text blocks without formatting. Make it visually structured and easy to read."),
        ("human", "Topic: {topic}\n\nResearch Data:\n{data}")
    ])
    
    chain = prompt | llm
    
    try:
        draft = chain.invoke({"topic": state['topic'], "data": data_summary})
        return {**state, "draft": draft.content, "logs": ["--- Writing Draft ---", "Draft generated."]}
    except Exception as e:
        print(f"Writer failed: {e}")
        return {**state, "draft": f"Failed to generate report for {state['topic']}. Error: {e}", "logs": ["--- Writing Draft ---", f"Writer failed: {e}"]}

def critique_node(state: AgentState) -> AgentState:
    """Reviews the draft for quality and hallucinations."""
    print("--- Critiquing Draft ---")
    
    critique_llm = llm.with_structured_output(Feedback)
    
    prompt = ChatPromptTemplate.from_messages([
        ("system", "You are a Strict Editor. Review the draft for completeness, accuracy, and adherence to the topic. Rate it 0-100."),
        ("human", "Topic: {topic}\n\nDraft:\n{draft}")
    ])
    
    chain = prompt | critique_llm
    
    try:
        feedback: Feedback = chain.invoke({"topic": state['topic'], "draft": state['draft']})
        count = state.get('critique_count', 0) + 1
        return {
            **state,
            "critique_score": feedback.score,
            "critique_feedback": feedback.critique,
            "critique_count": count,
            "logs": ["--- Critiquing Draft ---", f"Critique Score: {feedback.score}/100"],
            "current_query_index": 0
        }
    except Exception as e:
        print(f"Critique failed: {e}")
        return {
            **state,
            "critique_score": 100, # Pass through on error
            "critique_count": state.get('critique_count', 0) + 1,
            "logs": ["--- Critiquing Draft ---", f"Critique failed: {e}. Skipping critique."],
            "current_query_index": 0
        }

def save_memory_node(state: AgentState) -> AgentState:
    """Saves the final authorized report to Supabase."""
    print("--- Saving to Memory ---")
    # If we are here, the report is finalized (either good score or max retries)
    final_content = state['draft']
    try:
        tools.save_memory(state['topic'], final_content)
        return {**state, "final_report": final_content, "logs": ["--- Saving to Memory ---", "Report saved to database."]}
    except Exception as e:
        print(f"Save memory failed: {e}")
        return {**state, "final_report": final_content, "logs": ["--- Saving to Memory ---", f"Save memory failed: {e}. Continued anyway."]}
