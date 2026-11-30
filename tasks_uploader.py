import subprocess
import os
import sys

def setup_task(task_name):
    """Creates the required folder and file structure for a new task."""
    tasks_dir = "tasks"
    task_file_path = os.path.join(tasks_dir, f"{task_name}.py")

    if not os.path.exists(tasks_dir):
        os.makedirs(tasks_dir)
        print(f"Created directory: {tasks_dir}")
    
    # Create an empty placeholder file inside the tasks folder
    with open(task_file_path, 'w') as f:
        f.write(f"# Placeholder for task: {task_name}\n")
    
    print(f"Created initial task file: {task_file_path}")

def commit_and_push(commit_message):
    """
    Automates the git commit and push process for all changes in C:\Tools.
    Requires a pre-configured Git repository in this directory 
    and an existing 'origin' remote pointing to GitHub.
    Returns True if successful, False otherwise.
    """
    print("\n--- Starting Git Automation (Commit & Push) ---")

    try:
        # 1. Add all current staged/modified files 
        subprocess.run(["git", "add", "."], check=True, capture_output=True, text=True)
        print("✅ Files staged successfully.")

        # Check if there are changes to commit before attempting the commit
        result = subprocess.run(
            ["git", "diff", "--staged"], 
            check=False, capture_output=True, text=True
        )

        if not result.stdout or "nothing to commit" in result.stdout:
            print("⚠️ No staged changes detected. Skipping commit.")
            return False # Nothing was done

        # 2. Commit changes
        subprocess.run(["git", "commit", "-m", commit_message], check=True, capture_output=True, text=True)
        print(f"✅ Changes committed with message: '{commit_message}'")

        # 3. Push to remote (assumes 'origin' and 'main' are set up)
        subprocess.run(["git", "push", "origin", "main"], check=True, capture_output=True, text=True)
        print("✅ Changes pushed successfully to GitHub!")
        return True

    except subprocess.CalledProcessError as e:
        print(f"\n🚨 GIT ERROR OCCURRED! Could not complete push.")
        # Print standard error from git command if available
        if 'stderr' in e.stdout or 'stderr' in e.stderr:
             print("--- Git Output Error ---")
             print(e.stderr)
             print("-----------------------")
        else:
            print(f"Error details: {e}")
        return False
    except Exception as e:
        print(f"\n🚨 AN UNEXPECTED ERROR OCCURRED: {e}")
        return False

if __name__ == "__main__":
    args = sys.argv[1:]
    
    # Check for --upload-only flag (for manual pushes)
    if "--upload-only" in args:
        commit_msg = "chore: Automated code synchronization."
        commit_and_push(commit_msg)
        sys.exit(0)

    # Check if a task name was provided as a command-line argument (for creation + upload)
    if len(args) >= 1 and not args[0].startswith("--"):
        task = args[0]
        
        # Step 1: Setup the file structure first
        setup_task(task)
        
        # Step 2: Run Git operations (commit and push)
        commit_msg = f"FEAT: Added {task} task implementation."
        commit_and_push(commit_msg)
    else:
        print("Usage:")
        print("1. To create a new task AND upload changes: python tasks_uploader.py <task_name>")
        print("2. To ONLY upload existing local changes: python tasks_uploader.py --upload-only")