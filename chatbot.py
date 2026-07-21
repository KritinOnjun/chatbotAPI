from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.output_parsers import StrOutputParser
from langchain_google_genai import ChatGoogleGenerativeAI, GoogleGenerativeAIEmbeddings
from langchain_chroma import Chroma

from utils import create_prompt_template, format_context

CHAT_MODEL = "gemini-flash-latest"
EMBED_MODEL = "models/gemini-embedding-001"
db_path = "./data/chroma_db"
k = 5

prompt_template = create_prompt_template()
chat_history = []

llm = ChatGoogleGenerativeAI(model=CHAT_MODEL, temperature=0.3)

embeddings = GoogleGenerativeAIEmbeddings(model=EMBED_MODEL, task_type="retrieval_query")

db = Chroma(
    persist_directory=db_path,
    collection_name="products",
    embedding_function=embeddings
)

retriever = db.as_retriever(search_kwargs={"k": k})

chain = prompt_template | llm | StrOutputParser()

print("ผู้ช่วย QARE พร้อมให้บริการแล้วครับ\n")

while True:
    user_input = input("กำลังมองหาสินค้าแบบไหนอยู่คครับ? ")

    if user_input.lower() == "exit":
        break

    human_input = HumanMessage(content=user_input)

    response = chain.invoke({
        "context": format_context(retriever.invoke(user_input)),
        "chat_history": chat_history,
        "input": [human_input]
    })

    chat_history.append(human_input)
    chat_history.append(AIMessage(content=response))

    print("\nAnswer:", response, "\n")