import logging
import os
import subprocess
from datetime import datetime
from pathlib import Path

logger = logging.getLogger(__name__)


def run_cmd(cmd, cwd=None, env=None):
    """Run a shell command safely."""
    try:
        logger.debug(f"Running command: {' '.join(cmd)}")
        result = subprocess.run(
            cmd, cwd=cwd, env=env, capture_output=True, text=True, check=True
        )
        return result.returncode == 0
    except subprocess.CalledProcessError as e:
        logger.error(f"Git command failed: {' '.join(cmd)}")
        logger.error(f"Error output: {e.stderr}")
        return False
    except Exception as e:
        logger.error(f"Unexpected error running Git command: {e}")
        return False


def sync_to_git(output_dir: str, system_info: dict) -> bool:
    """Sync backup files to Git repository."""
    git_sync_enabled = os.getenv("GIT_SYNC_ENABLED", "false").lower() == "true"

    if not git_sync_enabled:
        logger.debug("Git sync is disabled.")
        return True

    git_remote_url = os.getenv("GIT_REMOTE_URL")
    if not git_remote_url:
        logger.error("GIT_SYNC_ENABLED is true but GIT_REMOTE_URL is not set.")
        return False

    git_ssh_key_path = os.getenv(
        "GIT_SSH_KEY_PATH", "/boot/config/ssh_github/id_ed25519"
    )

    hostname = system_info.get("hostname", "unknown")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    commit_message = f"Auto-backup: [{hostname}] {timestamp}"

    repo_dir = Path(output_dir)
    node_dir_name = f"infrastructure/{hostname}"
    node_dir = repo_dir / node_dir_name

    # Environment variables for Git commands
    git_env = os.environ.copy()
    git_env["GIT_SSH_COMMAND"] = (
        f"ssh -i {git_ssh_key_path} -o StrictHostKeyChecking=no"
    )

    try:
        # Check if output directory is already a git repo
        is_git_repo = (repo_dir / ".git").exists()

        if not is_git_repo:
            logger.info("Initializing Git repository...")
            if not run_cmd(["git", "init"], cwd=str(repo_dir)):
                return False

        # Configure remote
        logger.info("Configuring Git remote...")

        # Check if remote already exists
        check_remote = subprocess.run(
            ["git", "remote"], cwd=str(repo_dir), capture_output=True, text=True
        )

        if "origin" in check_remote.stdout:
            run_cmd(
                ["git", "remote", "set-url", "origin", git_remote_url],
                cwd=str(repo_dir),
            )
        else:
            run_cmd(
                ["git", "remote", "add", "origin", git_remote_url], cwd=str(repo_dir)
            )

        # Configure sparse-checkout to avoid pulling other nodes' files
        logger.info("Configuring sparse-checkout...")
        run_cmd(["git", "config", "core.sparseCheckout", "true"], cwd=str(repo_dir))

        sparse_checkout_file = repo_dir / ".git" / "info" / "sparse-checkout"
        sparse_checkout_file.parent.mkdir(parents=True, exist_ok=True)
        sparse_checkout_file.write_text(f"{node_dir_name}/*\n")

        # Fetch the latest changes from remote
        logger.info("Fetching remote changes...")
        run_cmd(["git", "fetch", "origin", "main"], cwd=str(repo_dir), env=git_env)

        # Determine if we should checkout or pull
        # Check if we have a tracking branch setup
        check_branch = subprocess.run(
            ["git", "branch", "--list", "main"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
        )

        if "main" not in check_branch.stdout:
            logger.info("Checking out main branch...")
            # Checkout remote main if it exists, otherwise create it
            check_remote_branch = subprocess.run(
                ["git", "ls-remote", "--heads", "origin", "main"],
                cwd=str(repo_dir),
                env=git_env,
                capture_output=True,
                text=True,
            )

            if "refs/heads/main" in check_remote_branch.stdout:
                run_cmd(
                    ["git", "checkout", "-b", "main", "--track", "origin/main"],
                    cwd=str(repo_dir),
                )
            else:
                run_cmd(["git", "checkout", "-b", "main"], cwd=str(repo_dir))
        else:
            logger.info("Rebasing on remote main...")
            # We are on main, rebase any remote changes
            run_cmd(
                ["git", "pull", "--rebase", "origin", "main"],
                cwd=str(repo_dir),
                env=git_env,
            )

        # Move backup files to the node directory
        logger.info(f"Moving backup files to {node_dir_name}...")
        node_dir.mkdir(parents=True, exist_ok=True)

        # We need to move all files that are not in the node_dir or .git directory
        for item in repo_dir.iterdir():
            if item.name == ".git" or item.name == "infrastructure":
                continue

            # Use shutil to move the file/directory
            import shutil

            target_path = node_dir / item.name

            # Remove target if it already exists to overwrite
            if target_path.exists():
                if target_path.is_dir():
                    shutil.rmtree(target_path)
                else:
                    target_path.unlink()

            shutil.move(str(item), str(target_path))

        # Add files to git
        logger.info("Adding files to Git...")
        run_cmd(["git", "add", "."], cwd=str(repo_dir))

        # Check if there are changes to commit
        status_check = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
        )

        if not status_check.stdout.strip():
            logger.info("No changes to commit to Git.")
            return True

        # Set git user info if not set
        run_cmd(
            ["git", "config", "user.name", "Unraid Config Guardian"], cwd=str(repo_dir)
        )
        run_cmd(
            ["git", "config", "user.email", f"guardian@{hostname}.local"],
            cwd=str(repo_dir),
        )

        # Commit changes
        logger.info(f"Committing changes: {commit_message}")
        if not run_cmd(["git", "commit", "-m", commit_message], cwd=str(repo_dir)):
            return False

        # Push changes
        logger.info("Pushing changes to remote...")
        if not run_cmd(
            ["git", "push", "-u", "origin", "main"], cwd=str(repo_dir), env=git_env
        ):
            return False

        logger.info("Git sync completed successfully.")
        return True

    except Exception as e:
        logger.error(f"Error during Git sync: {e}")
        return False
