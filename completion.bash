# Source once in an existing Bash terminal. Never run the deployment on Tab.
_franka_rt_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
_franka_rt_complete() {
    local rt_offset=1
    source "$_franka_rt_dir/rules.bash"
}
complete -F _franka_rt_complete -- franka-rt.sh ./franka-rt.sh "$_franka_rt_dir/franka-rt.sh"
