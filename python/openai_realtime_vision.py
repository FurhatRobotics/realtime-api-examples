"""Send a Furhat camera frame with each OpenAI Realtime voice turn."""

if __package__:
    from .openai_realtime import main
else:
    from openai_realtime import main


if __name__ == "__main__":
    main(vision=True)
